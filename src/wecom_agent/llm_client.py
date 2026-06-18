from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from wecom_agent.config import Settings
from wecom_agent.logging_utils import get_logger

try:
    from langchain_openai import ChatOpenAI
except Exception:  # pragma: no cover
    ChatOpenAI = None


@dataclass
class HTTPTransportConfig:
    endpoint: str
    headers: dict[str, str]
    model: str
    timeout_seconds: int
    disable_response_format: bool


@dataclass
class MockTransportConfig:
    text_response: str | None
    json_response: str | None


class LLMClient:
    """Creates low-level model clients/transports.

    这里只负责“底层客户端如何创建”：
    - http 模式：返回 HTTPTransportConfig
    - langchain 模式：返回 ChatOpenAI 实例

    真正的“发请求、取文本、取 JSON”逻辑不放在这里，
    而是交给更上层的 requester。
    """

    def __init__(self, settings: Settings, logger_name: str = "llm_client") -> None:
        self.settings = settings
        self.logger = get_logger(logger_name)

    def is_configured(self) -> bool:
        return bool(self.settings.llm_api_key)

    def mode(self) -> str:
        return (self.settings.llm_client_mode or "http").strip().lower()

    def create(self, *, temperature: float, expect_json_object: bool) -> Any:
        mode = self.mode()
        if mode == "mock":
            return self._create_mock_transport()
        if mode == "langchain":
            return self._create_langchain_client(temperature=temperature, expect_json_object=expect_json_object)
        return self._create_http_transport()

    def _create_http_transport(self) -> HTTPTransportConfig:
        return HTTPTransportConfig(
            endpoint=self._resolve_endpoint(),
            headers=self._build_headers(),
            model=self.settings.llm_model,
            timeout_seconds=self.settings.llm_timeout_seconds,
            disable_response_format=self.settings.llm_disable_response_format,
        )

    def _create_mock_transport(self) -> MockTransportConfig:
        return MockTransportConfig(
            text_response=self.settings.llm_mock_text_response,
            json_response=self.settings.llm_mock_json_response,
        )

    def _create_langchain_client(self, *, temperature: float, expect_json_object: bool) -> Any:
        if ChatOpenAI is None:
            raise RuntimeError("langchain mode requested, but langchain_openai is not installed")
        endpoint = self._resolve_endpoint()
        base_url = endpoint
        if endpoint.endswith("/chat/completions"):
            base_url = endpoint[: -len("/chat/completions")]

        model_kwargs: dict[str, Any] = {}
        if expect_json_object and not self.settings.llm_disable_response_format:
            model_kwargs["response_format"] = {"type": "json_object"}

        extra_kwargs: dict[str, Any] = {}
        if self.settings.llm_extra_headers:
            extra_kwargs["default_headers"] = dict(self.settings.llm_extra_headers)
        if model_kwargs:
            extra_kwargs["model_kwargs"] = model_kwargs

        return ChatOpenAI(
            model=self.settings.llm_model,
            api_key=self.settings.llm_api_key,
            base_url=base_url,
            timeout=self.settings.llm_timeout_seconds,
            temperature=temperature,
            **extra_kwargs,
        )

    def _resolve_endpoint(self) -> str:
        if self.settings.llm_endpoint_url:
            return self.settings.llm_endpoint_url.strip()
        base_url = (self.settings.llm_base_url or "https://api.openai.com/v1").rstrip("/")
        path = self.settings.llm_endpoint_path.strip() or "/chat/completions"
        if not path.startswith("/"):
            path = "/" + path
        return base_url + path

    def _build_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        auth_header = self.settings.llm_auth_header.strip()
        auth_scheme = self.settings.llm_auth_scheme.strip()
        if auth_header:
            if auth_scheme:
                headers[auth_header] = f"{auth_scheme} {self.settings.llm_api_key}"
            else:
                headers[auth_header] = str(self.settings.llm_api_key)
        for key, value in (self.settings.llm_extra_headers or {}).items():
            headers[str(key)] = str(value)
        return headers
