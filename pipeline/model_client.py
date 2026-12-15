"""统一的 LLM 调用客户端。

该模块通过 httpx 直接调用 OpenAI 兼容的 Chat Completions API，
支持 DeepSeek、Qwen 与 OpenAI 三种提供商，并提供重试、Token 估算与成本计算。
"""

from __future__ import annotations

import logging
import math
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_PROVIDER = "deepseek"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BASE_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0

_RETRYABLE_STATUS_CODES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
_MAX_ERROR_BODY_CHARS = 500


class LLMError(RuntimeError):
    """LLM 调用相关错误的基类。"""


class LLMConfigError(LLMError):
    """LLM 配置缺失或非法时抛出的异常。"""


class LLMAPIError(LLMError):
    """LLM API 调用失败时抛出的异常。

    Attributes:
        status_code: HTTP 状态码；网络层失败时为 None。
        retryable: 该错误是否适合重试。
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


@dataclass(slots=True, frozen=True)
class Usage:
    """Token 用量统计。

    Attributes:
        prompt_tokens: 输入 Token 数。
        completion_tokens: 输出 Token 数。
        total_tokens: 总 Token 数；未提供时由输入与输出自动求和。
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __post_init__(self) -> None:
        if self.prompt_tokens < 0 or self.completion_tokens < 0:
            raise ValueError("Token 数不能为负数")
        if self.total_tokens < 0:
            raise ValueError("total_tokens 不能为负数")
        if self.total_tokens == 0:
            object.__setattr__(
                self,
                "total_tokens",
                self.prompt_tokens + self.completion_tokens,
            )


@dataclass(slots=True, frozen=True)
class LLMResponse:
    """LLM 调用的统一返回结果。

    Attributes:
        content: 模型生成的文本内容。
        usage: Token 用量统计。
        model: 实际使用的模型标识。
        provider: 提供商标识。
        finish_reason: 模型返回的结束原因，可能为 None。
    """

    content: str
    usage: Usage
    model: str = ""
    provider: str = ""
    finish_reason: str | None = None


@dataclass(slots=True, frozen=True)
class TokenPricing:
    """每百万 Token 的美元单价。

    Attributes:
        input_per_million_usd: 输入 Token 每百万的美元价格。
        output_per_million_usd: 输出 Token 每百万的美元价格。
    """

    input_per_million_usd: float
    output_per_million_usd: float

    def __post_init__(self) -> None:
        if self.input_per_million_usd < 0 or self.output_per_million_usd < 0:
            raise ValueError("Token 单价不能为负数")


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """单个模型提供商的静态配置。

    Attributes:
        name: 提供商标识。
        api_key_envs: 按优先级读取 API Key 的环境变量名列表。
        model_env: 读取默认模型名的环境变量名。
        base_url_env: 读取 API Base URL 的环境变量名。
        default_base_url: 默认的 OpenAI 兼容 API Base URL。
    """

    name: str
    api_key_envs: tuple[str, ...]
    model_env: str
    base_url_env: str
    default_base_url: str


_PROVIDER_CONFIGS: dict[str, ProviderConfig] = {
    "deepseek": ProviderConfig(
        name="deepseek",
        api_key_envs=("DEEPSEEK_API_KEY",),
        model_env="DEEPSEEK_MODEL",
        base_url_env="DEEPSEEK_BASE_URL",
        default_base_url="https://api.deepseek.com/v1",
    ),
    "qwen": ProviderConfig(
        name="qwen",
        api_key_envs=("QWEN_API_KEY", "DASHSCOPE_API_KEY"),
        model_env="QWEN_MODEL",
        base_url_env="QWEN_BASE_URL",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    ),
    "openai": ProviderConfig(
        name="openai",
        api_key_envs=("OPENAI_API_KEY",),
        model_env="OPENAI_MODEL",
        base_url_env="OPENAI_BASE_URL",
        default_base_url="https://api.openai.com/v1",
    ),
}

# 参考单价（USD / 百万 Token），可能随官方定价调整，可通过环境变量覆盖。
_DEFAULT_PRICING: dict[str, TokenPricing] = {
    "deepseek": TokenPricing(
        input_per_million_usd=0.27,
        output_per_million_usd=1.10,
    ),
    "qwen": TokenPricing(
        input_per_million_usd=0.40,
        output_per_million_usd=1.20,
    ),
    "openai": TokenPricing(
        input_per_million_usd=2.50,
        output_per_million_usd=10.00,
    ),
}


class LLMProvider(ABC):
    """LLM 提供商的抽象基类。"""

    @property
    @abstractmethod
    def name(self) -> str:
        """返回提供商标识。

        Returns:
            提供商标识字符串，例如 "deepseek"。
        """

    @abstractmethod
    def chat(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> LLMResponse:
        """发送对话请求并返回统一响应。

        Args:
            messages: 符合 OpenAI 格式的消息列表，每项包含 role 与 content。
            model: 本次请求使用的模型名；为 None 时使用默认模型。
            temperature: 采样温度。
            max_tokens: 最大输出 Token 数；为 None 时不传给 API。
            timeout: 单次请求超时时间（秒）。

        Returns:
            LLMResponse 统一响应对象。

        Raises:
            LLMConfigError: 未配置模型名等必要参数时抛出。
            LLMAPIError: 网络请求或 API 返回错误时抛出。
        """


class OpenAICompatibleProvider(LLMProvider):
    """基于 OpenAI 兼容 Chat Completions API 的提供商实现。"""

    def __init__(
        self,
        *,
        name: str,
        api_key: str,
        base_url: str,
        default_model: str | None = None,
    ) -> None:
        """初始化提供商客户端。

        Args:
            name: 提供商标识，用于日志与响应标记。
            api_key: API 密钥，不能为空。
            base_url: OpenAI 兼容 API 的基础地址。
            default_model: 默认模型名，可为 None，在请求时再指定。

        Raises:
            LLMConfigError: name、api_key 或 base_url 为空时抛出。
        """
        if not name.strip():
            raise LLMConfigError("提供商名称不能为空")
        if not api_key.strip():
            raise LLMConfigError("API Key 不能为空")
        if not base_url.strip():
            raise LLMConfigError("API Base URL 不能为空")

        self._name = name.strip().lower()
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._default_model = default_model.strip() if default_model else None

    @property
    def name(self) -> str:
        """返回提供商标识。

        Returns:
            当前提供商标识字符串。
        """
        return self._name

    def chat(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> LLMResponse:
        """调用 OpenAI 兼容的 Chat Completions API。

        Args:
            messages: 符合 OpenAI 格式的消息列表，不能为空。
            model: 本次请求使用的模型名；为 None 时使用默认模型。
            temperature: 采样温度。
            max_tokens: 最大输出 Token 数；为 None 时不传给 API。
            timeout: 单次请求超时时间（秒），默认 60 秒。

        Returns:
            解析后的 LLMResponse 响应对象。

        Raises:
            ValueError: messages 为空、timeout 非正或 max_tokens 非正时抛出。
            LLMConfigError: 未配置可用模型名时抛出。
            LLMAPIError: 网络请求失败、超时或 API 返回错误时抛出。
        """
        if not messages:
            raise ValueError("messages 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        if max_tokens is not None and max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")

        resolved_model = (model or self._default_model or "").strip()
        if not resolved_model:
            raise LLMConfigError("未指定模型名，请通过参数或环境变量配置默认模型")

        payload: dict[str, Any] = {
            "model": resolved_model,
            "messages": [
                {
                    "role": str(message.get("role", "user")),
                    "content": str(message.get("content", "")),
                }
                for message in messages
            ],
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        logger.debug("requesting %s model=%s url=%s", self._name, resolved_model, url)

        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMAPIError(
                f"请求 {self._name} 超时（{timeout} 秒）",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMAPIError(
                f"请求 {self._name} 失败: {exc}",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            body = response.text.strip()[:_MAX_ERROR_BODY_CHARS]
            raise LLMAPIError(
                f"{self._name} API 返回 HTTP {response.status_code}: {body}",
                status_code=response.status_code,
                retryable=response.status_code in _RETRYABLE_STATUS_CODES,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMAPIError(
                f"{self._name} API 返回了非 JSON 响应",
                status_code=response.status_code,
                retryable=True,
            ) from exc

        return self._parse_response(data, resolved_model)

    def _parse_response(self, data: Any, resolved_model: str) -> LLMResponse:
        """解析 Chat Completions API 返回的 JSON 数据。

        Args:
            data: 已解析的响应 JSON 对象。
            resolved_model: 本次请求使用的模型名。

        Returns:
            LLMResponse 响应对象。

        Raises:
            LLMAPIError: 响应结构不符合预期时抛出。
        """
        if not isinstance(data, dict):
            raise LLMAPIError("响应 JSON 顶层必须是对象", retryable=True)

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMAPIError("响应缺少 choices 字段", retryable=True)

        first_choice = choices[0] if isinstance(choices[0], dict) else {}
        message = first_choice.get("message")
        if not isinstance(message, dict):
            raise LLMAPIError("响应缺少 choices[0].message 字段", retryable=True)

        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise LLMAPIError("响应 content 字段类型异常", retryable=True)

        usage_data = data.get("usage")
        if not isinstance(usage_data, dict):
            usage_data = {}
        prompt_tokens = _as_non_negative_int(usage_data.get("prompt_tokens"))
        completion_tokens = _as_non_negative_int(usage_data.get("completion_tokens"))
        total_tokens = _as_non_negative_int(usage_data.get("total_tokens"))
        usage = Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

        finish_reason = first_choice.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            finish_reason = None

        response_model = data.get("model")
        if not isinstance(response_model, str) or not response_model:
            response_model = resolved_model

        return LLMResponse(
            content=content,
            usage=usage,
            model=response_model,
            provider=self._name,
            finish_reason=finish_reason,
        )


def _as_non_negative_int(value: Any) -> int:
    """将 API 返回的 Token 数安全转换为非负整数。

    Args:
        value: API 响应中的原始字段值。

    Returns:
        非法或负数时返回 0，否则返回对应整数。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def get_pricing(provider_name: str) -> TokenPricing:
    """获取指定提供商的 Token 单价。

    默认使用内置参考单价，可通过环境变量
    ``{PROVIDER}_INPUT_PRICE_PER_1M`` 与 ``{PROVIDER}_OUTPUT_PRICE_PER_1M`` 覆盖。

    Args:
        provider_name: 提供商标识，例如 "deepseek"。

    Returns:
        对应提供商的 TokenPricing 对象。

    Raises:
        LLMConfigError: 提供商未知或环境变量价格非法时抛出。
    """
    key = provider_name.strip().lower()
    default_pricing = _DEFAULT_PRICING.get(key)
    if default_pricing is None:
        supported = ", ".join(sorted(_DEFAULT_PRICING))
        raise LLMConfigError(f"不支持的提供商: {provider_name!r}，可选: {supported}")

    prefix = key.upper()
    input_price = _read_env_float(
        f"{prefix}_INPUT_PRICE_PER_1M",
        default_pricing.input_per_million_usd,
    )
    output_price = _read_env_float(
        f"{prefix}_OUTPUT_PRICE_PER_1M",
        default_pricing.output_per_million_usd,
    )
    return TokenPricing(
        input_per_million_usd=input_price,
        output_per_million_usd=output_price,
    )


def _read_env_float(env_name: str, default: float) -> float:
    """读取浮点型环境变量。

    Args:
        env_name: 环境变量名。
        default: 变量未设置时使用的默认值。

    Returns:
        解析后的非负浮点数。

    Raises:
        LLMConfigError: 环境变量不是合法非负数字时抛出。
    """
    raw = os.environ.get(env_name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise LLMConfigError(f"环境变量 {env_name} 不是合法数字: {raw!r}") from exc
    if not math.isfinite(value) or value < 0:
        raise LLMConfigError(f"环境变量 {env_name} 必须为非负有限数字: {raw!r}")
    return value


def estimate_tokens(text: str) -> int:
    """粗略估算一段文本占用的 Token 数。

    该函数仅用于本地估算：CJK 字符按 1 字符 1 Token 计算，
    其余字符按约 4 字符 1 Token 计算，结果不等于官方 tokenizer 的精确值。

    Args:
        text: 待估算的文本。

    Returns:
        估算得到的 Token 数；空文本返回 0。
    """
    if not text:
        return 0
    cjk_count = sum(1 for char in text if _is_cjk(char))
    other_count = len(text) - cjk_count
    return cjk_count + math.ceil(other_count / 4)


def estimate_messages_tokens(messages: Sequence[Mapping[str, str]]) -> int:
    """粗略估算一组对话消息占用的输入 Token 数。

    Args:
        messages: 符合 OpenAI 格式的消息列表。

    Returns:
        估算得到的消息 Token 总数，包含每条消息的固定开销。
    """
    total = 2
    for message in messages:
        total += 4
        total += estimate_tokens(str(message.get("role", "")))
        total += estimate_tokens(str(message.get("content", "")))
    return total


def _is_cjk(char: str) -> bool:
    """判断字符是否属于常见 CJK 字符范围。

    Args:
        char: 单个字符。

    Returns:
        属于 CJK 字符时返回 True，否则返回 False。
    """
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def calculate_cost(
    usage: Usage,
    provider: str = DEFAULT_PROVIDER,
    pricing: TokenPricing | None = None,
) -> float:
    """按 Token 用量计算调用成本（USD）。

    Args:
        usage: Token 用量统计。
        provider: 提供商标识，未显式传入 pricing 时用于查询单价。
        pricing: 自定义 TokenPricing；为 None 时使用提供商单价。

    Returns:
        估算成本，单位为美元。
    """
    resolved_pricing = pricing if pricing is not None else get_pricing(provider)
    input_cost = (
        usage.prompt_tokens * resolved_pricing.input_per_million_usd / 1_000_000
    )
    output_cost = (
        usage.completion_tokens * resolved_pricing.output_per_million_usd / 1_000_000
    )
    return input_cost + output_cost


def _resolve_provider_name(provider_name: str | None) -> str:
    """解析并校验提供商名称。

    Args:
        provider_name: 显式传入的提供商名称；为 None 时读取 LLM_PROVIDER。

    Returns:
        规范化后的提供商名称。

    Raises:
        LLMConfigError: 提供商不在支持列表中时抛出。
    """
    candidate = (
        provider_name if provider_name is not None else os.environ.get("LLM_PROVIDER")
    )
    resolved = (candidate or DEFAULT_PROVIDER).strip().lower()
    if resolved not in _PROVIDER_CONFIGS:
        supported = ", ".join(sorted(_PROVIDER_CONFIGS))
        raise LLMConfigError(
            f"不支持的 LLM_PROVIDER: {resolved!r}，可选: {supported}"
        )
    return resolved


def _resolve_api_key(config: ProviderConfig, api_key: str | None) -> str:
    """按参数或环境变量解析 API Key。

    Args:
        config: 提供商配置。
        api_key: 显式传入的 API Key，可为 None。

    Returns:
        非空 API Key 字符串。

    Raises:
        LLMConfigError: 未找到 API Key 时抛出。
    """
    if api_key is not None and api_key.strip():
        return api_key.strip()
    for env_name in config.api_key_envs:
        value = os.environ.get(env_name)
        if value and value.strip():
            return value.strip()
    env_names = " 或 ".join(config.api_key_envs)
    raise LLMConfigError(f"未配置 {config.name} API Key，请设置环境变量 {env_names}")


def _resolve_base_url(config: ProviderConfig, base_url: str | None) -> str:
    """按参数或环境变量解析 API Base URL。

    Args:
        config: 提供商配置。
        base_url: 显式传入的 Base URL，可为 None。

    Returns:
        去掉尾部斜杠的 Base URL。

    Raises:
        LLMConfigError: Base URL 为空时抛出。
    """
    if base_url is not None and base_url.strip():
        return base_url.strip().rstrip("/")
    for env_name in (config.base_url_env, "LLM_BASE_URL"):
        value = os.environ.get(env_name)
        if value and value.strip():
            return value.strip().rstrip("/")
    return config.default_base_url


def _resolve_model(
    config: ProviderConfig,
    model: str | None,
) -> str | None:
    """解析默认模型名，不强制要求配置存在。

    Args:
        config: 提供商配置。
        model: 显式传入的模型名，可为 None。

    Returns:
        解析得到的模型名；未配置时返回 None。
    """
    if model is not None and model.strip():
        return model.strip()
    specific = os.environ.get(config.model_env)
    if specific and specific.strip():
        return specific.strip()
    shared = os.environ.get("LLM_MODEL")
    if shared and shared.strip():
        return shared.strip()
    return None


def create_provider(
    provider_name: str | None = None,
    *,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> OpenAICompatibleProvider:
    """根据环境变量或显式参数创建模型提供商客户端。

    环境变量约定：
    - ``LLM_PROVIDER``：提供商，默认 ``deepseek``。
    - ``DEEPSEEK_API_KEY`` / ``QWEN_API_KEY``（或 ``DASHSCOPE_API_KEY``）/
      ``OPENAI_API_KEY``：对应提供商的 API Key。
    - ``DEEPSEEK_MODEL`` / ``QWEN_MODEL`` / ``OPENAI_MODEL`` 或 ``LLM_MODEL``：
      默认模型名。
    - ``DEEPSEEK_BASE_URL`` / ``QWEN_BASE_URL`` / ``OPENAI_BASE_URL`` 或
      ``LLM_BASE_URL``：自定义 API 地址。

    Args:
        provider_name: 显式指定提供商；为 None 时读取 LLM_PROVIDER。
        api_key: 显式指定 API Key；为 None 时从环境变量读取。
        model: 显式指定默认模型；为 None 时从环境变量读取。
        base_url: 显式指定 API Base URL；为 None 时从环境变量读取。

    Returns:
        配置完成的 OpenAICompatibleProvider 实例。

    Raises:
        LLMConfigError: 提供商不支持或缺少必要配置时抛出。
    """
    resolved_name = _resolve_provider_name(provider_name)
    config = _PROVIDER_CONFIGS[resolved_name]
    resolved_key = _resolve_api_key(config, api_key)
    resolved_base_url = _resolve_base_url(config, base_url)
    resolved_model = _resolve_model(config, model)
    return OpenAICompatibleProvider(
        name=config.name,
        api_key=resolved_key,
        base_url=resolved_base_url,
        default_model=resolved_model,
    )


def chat_with_retry(
    provider: LLMProvider,
    messages: Sequence[Mapping[str, str]],
    *,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
    max_backoff_seconds: float = MAX_BACKOFF_SECONDS,
) -> LLMResponse:
    """带指数退避重试的对话调用。

    默认在首次请求失败后最多重试 3 次，仅对超时、网络错误与可重试
    HTTP 状态码进行重试；参数错误或 4xx 鉴权错误会立即抛出。

    Args:
        provider: 已创建的 LLM 提供商实例。
        messages: 符合 OpenAI 格式的消息列表。
        model: 本次请求使用的模型名；为 None 时使用提供商默认模型。
        temperature: 采样温度。
        max_tokens: 最大输出 Token 数。
        timeout: 单次请求超时时间（秒），默认 60 秒。
        max_retries: 最大重试次数，默认 3 次。
        base_backoff_seconds: 首次重试的基础等待秒数。
        max_backoff_seconds: 单次退避等待的上限秒数。

    Returns:
        LLMResponse 统一响应对象。

    Raises:
        ValueError: max_retries 或退避参数非法时抛出。
        LLMConfigError: 未配置模型名时抛出。
        LLMAPIError: 最终仍失败或遇到不可重试错误时抛出。
    """
    if max_retries < 0:
        raise ValueError("max_retries 不能为负数")
    if base_backoff_seconds < 0 or max_backoff_seconds < 0:
        raise ValueError("退避时间不能为负数")

    total_attempts = max_retries + 1
    last_error: LLMAPIError | None = None
    for attempt in range(1, total_attempts + 1):
        try:
            return provider.chat(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
            )
        except LLMAPIError as exc:
            last_error = exc
            if not exc.retryable or attempt >= total_attempts:
                raise
            delay = min(
                base_backoff_seconds * (2 ** (attempt - 1)),
                max_backoff_seconds,
            )
            logger.warning(
                "调用 %s 失败（第 %d/%d 次）: %s；%.1f 秒后重试",
                provider.name,
                attempt,
                total_attempts,
                exc,
                delay,
            )
            time.sleep(delay)

    if last_error is not None:
        raise last_error
    raise LLMError("重试流程异常结束")


def quick_chat(
    prompt: str,
    *,
    system_prompt: str | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> LLMResponse:
    """使用一句话 prompt 快速调用默认 LLM。

    Args:
        prompt: 用户输入内容，不能为空。
        system_prompt: 可选的 system 消息内容。
        provider_name: 可选提供商名称；为 None 时读取 LLM_PROVIDER。
        model: 可选模型名；为 None 时读取环境变量中的默认模型。
        temperature: 采样温度。
        max_tokens: 最大输出 Token 数。
        timeout: 单次请求超时时间（秒），默认 60 秒。
        max_retries: 最大重试次数，默认 3 次。

    Returns:
        LLMResponse 统一响应对象。

    Raises:
        ValueError: prompt 为空时抛出。
        LLMError: 配置缺失或最终调用失败时抛出。
    """
    if not prompt or not prompt.strip():
        raise ValueError("prompt 不能为空")

    provider = create_provider(provider_name, model=model)
    messages: list[dict[str, str]] = []
    if system_prompt and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    return chat_with_retry(
        provider,
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        max_retries=max_retries,
    )


def _main() -> None:
    """运行模块的本地自检与可选真实调用示例。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    sample_text = "LangGraph 是一个用于构建有状态 Agent 工作流的编排框架。"
    logger.info("Token 估算示例: %d", estimate_tokens(sample_text))

    sample_usage = Usage(prompt_tokens=1000, completion_tokens=500)
    for name in sorted(_DEFAULT_PRICING):
        cost = calculate_cost(sample_usage, provider=name)
        logger.info("%s 成本估算示例: $%.6f", name, cost)

    provider_name = _resolve_provider_name(None)
    logger.info("当前 LLM_PROVIDER=%s", provider_name)
    try:
        response = quick_chat("用一句话解释什么是 Harness Engineering。")
    except LLMConfigError as exc:
        logger.warning("跳过真实调用，LLM 配置不完整: %s", exc)
    except LLMError as exc:
        logger.error("LLM 调用失败: %s", exc)
    else:
        logger.info("模型回复: %s", response.content)
        logger.info("用量: %s", response.usage)
        logger.info(
            "本次估算成本: $%.6f",
            calculate_cost(response.usage, provider=provider_name),
        )


if __name__ == "__main__":
    _main()
