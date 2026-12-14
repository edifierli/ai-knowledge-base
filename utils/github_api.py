"""GitHub REST API 工具函数。

该模块只依赖 Python 标准库，提供获取仓库基本信息的最小封装。
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import asdict, dataclass

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 3

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_MAX_BACKOFF_SECONDS = 30.0
_MAX_ERROR_BODY_CHARS = 300


class GitHubAPIError(RuntimeError):
    """GitHub API 调用失败时抛出的异常。

    Attributes:
        status_code: HTTP 状态码；网络层失败时为 None。
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True, frozen=True)
class RepoInfo:
    """GitHub 仓库的基本信息。

    Attributes:
        full_name: 仓库全名，格式为 "owner/repo"。
        description: 仓库描述，可能为 None。
        stargazers_count: Star 数。
        forks_count: Fork 数。
        html_url: 仓库网页地址。
        language: 主要语言，可能为 None。
    """

    full_name: str
    description: str | None
    stargazers_count: int
    forks_count: int
    html_url: str
    language: str | None

    def to_dict(self) -> dict[str, object]:
        """将仓库信息转换为可序列化的字典。

        Returns:
            字段名与属性名一致的普通字典。
        """
        return asdict(self)


def fetch_repo_info(
    owner: str,
    repo: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    token: str | None = None,
) -> RepoInfo:
    """从 GitHub API 获取指定仓库的基本信息。

    Args:
        owner: 仓库所属用户或组织，例如 "openai"。
        repo: 仓库名称，例如 "whisper"。
        timeout: 单次请求的超时时间（秒）。
        max_retries: 遇到限流或服务端错误时的最大重试次数。
        token: GitHub 个人访问令牌；为 None 时读取环境变量 GITHUB_TOKEN。

    Returns:
        包含 Star 数、Fork 数、描述等字段的仓库信息。

    Raises:
        ValueError: owner 或 repo 为空，或 max_retries 为负数。
        GitHubAPIError: 仓库不存在、鉴权失败，或重试后仍然失败。
    """
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        raise ValueError("owner 和 repo 均不能为空")
    if max_retries < 0:
        raise ValueError("max_retries 不能为负数")

    resolved_token = token if token is not None else os.environ.get("GITHUB_TOKEN")
    url = (
        f"{GITHUB_API_BASE}/repos/"
        f"{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repo, safe='')}"
    )
    headers = _build_headers(resolved_token)

    for attempt in range(max_retries + 1):
        try:
            payload = _get_json(url, headers=headers, timeout=timeout)
            return _parse_repo_info(payload, owner=owner, repo=repo)
        except urllib.error.HTTPError as exc:
            status_code = exc.code
            message = _extract_error_message(exc)
            if status_code == 404:
                raise GitHubAPIError(
                    f"仓库不存在或无权访问: {owner}/{repo}",
                    status_code=status_code,
                ) from exc
            if status_code not in _RETRYABLE_STATUS_CODES:
                raise GitHubAPIError(
                    f"GitHub API 返回 {status_code}: {message}",
                    status_code=status_code,
                ) from exc
            if attempt >= max_retries:
                raise GitHubAPIError(
                    f"GitHub API 返回 {status_code}，重试 {max_retries} 次后仍失败: {message}",
                    status_code=status_code,
                ) from exc
            delay = _retry_delay(attempt, exc.headers.get("Retry-After"))
            logger.warning(
                "GitHub API 返回 %d，%.1f 秒后重试（第 %d/%d 次）",
                status_code,
                delay,
                attempt + 1,
                max_retries,
            )
            time.sleep(delay)
        except (TimeoutError, urllib.error.URLError, json.JSONDecodeError) as exc:
            if attempt >= max_retries:
                raise GitHubAPIError(
                    f"请求 GitHub API 失败，重试 {max_retries} 次后仍失败: {exc}"
                ) from exc
            delay = _retry_delay(attempt)
            logger.warning(
                "请求 GitHub API 失败，%.1f 秒后重试（第 %d/%d 次）: %s",
                delay,
                attempt + 1,
                max_retries,
                exc,
            )
            time.sleep(delay)

    raise GitHubAPIError("请求 GitHub API 失败：重试循环意外结束")


def _build_headers(token: str | None) -> dict[str, str]:
    """构造 GitHub API 请求头。

    Args:
        token: 可选的 GitHub 个人访问令牌。

    Returns:
        可直接传给 urllib 的请求头字典。
    """
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-knowledge-base",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get_json(url: str, *, headers: Mapping[str, str], timeout: float) -> object:
    """发送 GET 请求并解析 JSON 响应。

    Args:
        url: 完整的请求地址。
        headers: 请求头。
        timeout: 超时时间（秒）。

    Returns:
        解析后的 JSON 数据。

    Raises:
        urllib.error.HTTPError: 服务端返回非 2xx 状态码。
        urllib.error.URLError: 网络层错误。
        json.JSONDecodeError: 响应不是合法 JSON。
    """
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw_body = response.read()
        charset = response.headers.get_content_charset() or "utf-8"
    return json.loads(raw_body.decode(charset))


def _parse_repo_info(payload: object, *, owner: str, repo: str) -> RepoInfo:
    """将 GitHub API 响应转换为 RepoInfo。

    Args:
        payload: GitHub API 返回的 JSON 数据。
        owner: 仓库所属用户或组织，仅用于错误信息。
        repo: 仓库名称，仅用于错误信息。

    Returns:
        解析后的仓库信息。

    Raises:
        GitHubAPIError: 响应不是 JSON 对象，或缺少必要字段。
    """
    if not isinstance(payload, dict):
        raise GitHubAPIError(f"GitHub API 返回了非对象响应: {owner}/{repo}")

    description = payload.get("description")
    language = payload.get("language")

    try:
        return RepoInfo(
            full_name=str(payload["full_name"]),
            description=description if isinstance(description, str) else None,
            stargazers_count=int(payload["stargazers_count"]),
            forks_count=int(payload["forks_count"]),
            html_url=str(payload["html_url"]),
            language=language if isinstance(language, str) else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GitHubAPIError(
            f"GitHub API 响应缺少必要字段: {owner}/{repo}"
        ) from exc


def _retry_delay(attempt: int, retry_after: str | None = None) -> float:
    """计算下一次重试前的等待时间。

    Args:
        attempt: 当前重试序号，从 0 开始。
        retry_after: 响应头 Retry-After 的值。

    Returns:
        等待秒数，优先使用 Retry-After，否则使用指数退避。
    """
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), _MAX_BACKOFF_SECONDS)
        except ValueError:
            logger.debug("无法解析 Retry-After: %s", retry_after)
    return min(2.0**attempt, _MAX_BACKOFF_SECONDS)


def _extract_error_message(exc: urllib.error.HTTPError) -> str:
    """从 HTTPError 中提取可读的错误信息。

    Args:
        exc: urllib 抛出的 HTTPError。

    Returns:
        服务端返回的 message 字段，或截断后的原始响应体。
    """
    try:
        body = exc.read().decode("utf-8", errors="replace")
    except OSError:
        return str(exc.reason)

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body[:_MAX_ERROR_BODY_CHARS] or str(exc.reason)

    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return payload["message"]
    return body[:_MAX_ERROR_BODY_CHARS] or str(exc.reason)


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "GITHUB_API_BASE",
    "GitHubAPIError",
    "RepoInfo",
    "fetch_repo_info",
]
