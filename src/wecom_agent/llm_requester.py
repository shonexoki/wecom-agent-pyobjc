from __future__ import annotations

import json
from typing import Any
from urllib import request

from wecom_agent.llm_client import HTTPTransportConfig, LLMClient, MockTransportConfig
from wecom_agent.redaction_service import RedactionService

try:
    from langchain_core.messages import HumanMessage, SystemMessage
except Exception:  # pragma: no cover
    HumanMessage = None
    SystemMessage = None


class LLMRequester:
    """Unified request entry for business services.

    这里负责：
    1. 打日志
    2. 发起真实调用
    3. 解析文本/JSON 结果

    业务层只关心“我要文本”还是“我要 JSON”，
    不需要关心底层到底是 HTTP 还是 LangChain。
    """

    def __init__(self, client: LLMClient) -> None:
        self.client = client
        self.logger = client.logger
        self.settings = client.settings
        self.redaction_service = RedactionService(self.settings, logger_name=f"{client.logger.name}.redaction")
        self._mock_text_index = 0
        self._mock_json_index = 0
        self._override_mock_text_responses: list[Any] | None = None
        self._override_mock_json_responses: list[Any] | None = None

    def is_configured(self) -> bool:
        return self.client.is_configured()

    def request_json_object(
        self,
        *,
        system_prompt: str,
        user_payload: dict[str, Any],
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        content = self.request_text(
            system_prompt=system_prompt,
            user_payload=user_payload,
            temperature=temperature,
            expect_json_object=True,
        )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            parsed = json.loads(self._extract_json_object(content))
        if not isinstance(parsed, dict):
            raise ValueError("LLM response content is not a JSON object")
        return parsed

    def request_text(
        self,
        *,
        system_prompt: str,
        user_payload: dict[str, Any],
        temperature: float = 0.1,
        expect_json_object: bool = False,
    ) -> str:
        if not self.is_configured():
            raise ValueError("LLM client is not configured")

        mode = self.client.mode()
        self.logger.debug(
            "llm request prepared mode=%s model=%s expect_json=%s extra_headers=%s",
            mode,
            self.settings.llm_model,
            expect_json_object,
            sorted((self.settings.llm_extra_headers or {}).keys()),
        )
        self.logger.debug("llm system prompt:\n%s", system_prompt)
        self.logger.debug("llm user payload:\n%s", json.dumps(user_payload, ensure_ascii=False, indent=2))

        low_level_client = self.client.create(
            temperature=temperature,
            expect_json_object=expect_json_object,
        )
        if isinstance(low_level_client, MockTransportConfig):
            return self._request_via_mock(
                transport=low_level_client,
                expect_json_object=expect_json_object,
            )
        outbound_payload_result = self.redaction_service.sanitize_payload(user_payload)
        outbound_payload = outbound_payload_result.value
        self.logger.debug(
            "llm outbound payload sanitized enabled=%s replacements=%s categories=%s",
            self.redaction_service.is_enabled(),
            outbound_payload_result.replacement_count,
            outbound_payload_result.counts_by_category(),
        )
        if outbound_payload_result.replacements:
            self.logger.debug(
                "llm outbound redaction mapping=%s",
                json.dumps(outbound_payload_result.mapping_rows(), ensure_ascii=False),
            )
        if isinstance(low_level_client, HTTPTransportConfig):
            return self._request_via_http(
                transport=low_level_client,
                system_prompt=system_prompt,
                user_payload=outbound_payload,
                temperature=temperature,
                expect_json_object=expect_json_object,
            )
        return self._request_via_langchain(
            llm=low_level_client,
            system_prompt=system_prompt,
            user_payload=outbound_payload,
        )

    def _request_via_http(
        self,
        *,
        transport: HTTPTransportConfig,
        system_prompt: str,
        user_payload: dict[str, Any],
        temperature: float,
        expect_json_object: bool,
    ) -> str:
        payload: dict[str, Any] = {
            "model": transport.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            "temperature": temperature,
        }
        if expect_json_object and not transport.disable_response_format:
            payload["response_format"] = {"type": "json_object"}

        req = request.Request(
            transport.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=transport.headers,
            method="POST",
        )
        with request.urlopen(req, timeout=transport.timeout_seconds) as resp:
            body = resp.read().decode("utf-8")
        self.logger.debug("llm raw response body:\n%s", body)
        raw = json.loads(body)
        content = self._extract_http_content(raw)
        self.logger.debug("llm raw content: %s", content)
        return content

    def _request_via_langchain(
        self,
        *,
        llm: Any,
        system_prompt: str,
        user_payload: dict[str, Any],
    ) -> str:
        if SystemMessage is None or HumanMessage is None:
            raise RuntimeError("langchain message types are not available")
        response = llm.invoke(
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=json.dumps(user_payload, ensure_ascii=False)),
            ]
        )
        content = self._normalize_langchain_content(getattr(response, "content", None))
        self.logger.debug("llm raw content: %s", content)
        return content

    def _request_via_mock(
        self,
        *,
        transport: MockTransportConfig,
        expect_json_object: bool,
    ) -> str:
        if expect_json_object:
            content = self._next_mock_response(
                self.settings.llm_mock_json_responses,
                single_fallback=transport.json_response,
                kind="json",
            )
            if not content:
                content = json.dumps(
                    {
                        "ok": True,
                        "mode": "mock",
                        "summary": "mock json response",
                    },
                    ensure_ascii=False,
                )
            self.logger.debug("llm mock json content: %s", content)
            return content
        content = self._next_mock_response(
            self.settings.llm_mock_text_responses,
            single_fallback=transport.text_response,
            kind="text",
        ) or "mock text response"
        self.logger.debug("llm mock text content: %s", content)
        return content

    def _next_mock_response(self, sequence_raw: str | None, *, single_fallback: str | None, kind: str) -> str:
        override_sequence = self._override_mock_json_responses if kind == "json" else self._override_mock_text_responses
        if override_sequence:
            if kind == "json":
                index = min(self._mock_json_index, len(override_sequence) - 1)
                self._mock_json_index += 1
            else:
                index = min(self._mock_text_index, len(override_sequence) - 1)
                self._mock_text_index += 1
            value = override_sequence[index]
            if isinstance(value, str):
                return value.strip()
            return json.dumps(value, ensure_ascii=False)
        if sequence_raw:
            try:
                sequence = json.loads(sequence_raw)
            except Exception:
                sequence = None
            if isinstance(sequence, list) and sequence:
                if kind == "json":
                    index = min(self._mock_json_index, len(sequence) - 1)
                    self._mock_json_index += 1
                else:
                    index = min(self._mock_text_index, len(sequence) - 1)
                    self._mock_text_index += 1
                value = sequence[index]
                if isinstance(value, str):
                    return value.strip()
                return json.dumps(value, ensure_ascii=False)
        return (single_fallback or "").strip()

    def _extract_http_content(self, raw: dict[str, Any]) -> str:
        choices = raw.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0] or {}
            message = first.get("message")
            if isinstance(message, dict):
                content = self._normalize_http_content_field(message.get("content"))
                if content is not None:
                    return content
            text = first.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()
        output_text = raw.get("output_text")
        if isinstance(output_text, str) and output_text.strip():
            return output_text.strip()
        raise KeyError("unable to extract LLM content from response payload")

    @staticmethod
    def _normalize_http_content_field(content: Any) -> str | None:
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str) and item.strip():
                    parts.append(item.strip())
                    continue
                if not isinstance(item, dict):
                    continue
                item_type = str(item.get("type", "") or "").strip().lower()
                if item_type in {"text", "output_text"}:
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        parts.append(text.strip())
            if parts:
                return "\n".join(parts)
        return None

    @staticmethod
    def _normalize_langchain_content(content: Any) -> str:
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str) and item.strip():
                    parts.append(item.strip())
                    continue
                if not isinstance(item, dict):
                    continue
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
            if parts:
                return "\n".join(parts)
        raise ValueError("unable to normalize LangChain response content")

    @staticmethod
    def _extract_json_object(content: str) -> str:
        start = content.find("{")
        end = content.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise json.JSONDecodeError("No JSON object found", content, 0)
        return content[start : end + 1]
