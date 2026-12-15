"""校验知识条目 JSON 文件的命令行工具。

用法:
    python hooks/validate_json.py <json_file> [json_file2 ...]

支持传入单个文件、多个文件以及通配符模式（例如 ``knowledge/**/*.json``）。
校验全部通过时返回退出码 0；存在输入、解析或字段校验错误时返回退出码 1。
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

REQUIRED_FIELDS: dict[str, type] = {
    "id": str,
    "title": str,
    "source_url": str,
    "summary": str,
    "tags": list,
    "status": str,
}

ALLOWED_STATUSES: tuple[str, ...] = ("draft", "review", "published", "archived")
ALLOWED_AUDIENCES: tuple[str, ...] = ("beginner", "intermediate", "advanced")

MIN_SUMMARY_LENGTH = 20
MIN_TAGS = 1
MIN_SCORE = 1
MAX_SCORE = 10

WILDCARD_CHARS = frozenset("*?[")
ID_PATTERN = re.compile(
    r"^(?P<source>[a-z][a-z0-9_]*(?:-[a-z0-9_]+)*)-"
    r"(?P<date>\d{8})-(?P<sequence>\d{3})$"
)


def _is_valid_date(value: str) -> bool:
    """判断 YYYYMMDD 格式的字符串是否为真实存在的日期。

    Args:
        value: 8 位日期字符串。

    Returns:
        日期合法时返回 True，否则返回 False。
    """
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


def _is_valid_url(value: str) -> bool:
    """判断字符串是否为合法的 http(s) URL。

    Args:
        value: 待校验的 URL 字符串。

    Returns:
        协议为 http/https 且包含主机名时返回 True，否则返回 False。
    """
    if any(char.isspace() for char in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def validate_entry(data: Any) -> list[str]:
    """校验单条知识条目数据并返回错误列表。

    Args:
        data: 已解析的 JSON 数据，通常应为字典。

    Returns:
        错误信息列表；空列表表示校验通过。
    """
    if not isinstance(data, dict):
        return ["顶层 JSON 必须是对象（dict）"]

    errors: list[str] = []

    for field, expected_type in REQUIRED_FIELDS.items():
        if field not in data:
            errors.append(f"缺少必填字段: {field}")
            continue
        value = data[field]
        if not isinstance(value, expected_type):
            errors.append(
                f"字段 {field} 类型错误: 期望 {expected_type.__name__}，"
                f"实际 {type(value).__name__}"
            )

    entry_id = data.get("id")
    if isinstance(entry_id, str):
        match = ID_PATTERN.fullmatch(entry_id)
        if match is None:
            errors.append(
                f"id 格式错误: {entry_id!r}，应为 {{source}}-YYYYMMDD-NNN"
            )
        elif not _is_valid_date(match.group("date")):
            errors.append(f"id 中的日期无效: {entry_id!r}")

    source_url = data.get("source_url")
    if isinstance(source_url, str) and not _is_valid_url(source_url):
        errors.append(
            f"source_url 格式错误: {source_url!r}，需为 http(s) URL"
        )

    summary = data.get("summary")
    if isinstance(summary, str):
        stripped_summary = summary.strip()
        if len(stripped_summary) < MIN_SUMMARY_LENGTH:
            errors.append(
                f"summary 长度不足: 至少 {MIN_SUMMARY_LENGTH} 个字符，"
                f"当前 {len(stripped_summary)} 个"
            )

    tags = data.get("tags")
    if isinstance(tags, list) and len(tags) < MIN_TAGS:
        errors.append(f"tags 至少需要 {MIN_TAGS} 个标签")

    status = data.get("status")
    if isinstance(status, str) and status not in ALLOWED_STATUSES:
        allowed = "/".join(ALLOWED_STATUSES)
        errors.append(f"status 无效: {status!r}，允许值: {allowed}")

    if "score" in data:
        score = data["score"]
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            errors.append(
                f"score 类型错误: 期望数字，实际 {type(score).__name__}"
            )
        elif not MIN_SCORE <= score <= MAX_SCORE:
            errors.append(
                f"score 超出范围: {score!r}，应在 {MIN_SCORE}-{MAX_SCORE} 之间"
            )

    if "audience" in data:
        audience = data["audience"]
        if not isinstance(audience, str):
            errors.append(
                f"audience 类型错误: 期望 str，实际 {type(audience).__name__}"
            )
        elif audience not in ALLOWED_AUDIENCES:
            allowed = "/".join(ALLOWED_AUDIENCES)
            errors.append(f"audience 无效: {audience!r}，允许值: {allowed}")

    return errors


def validate_file(path: Path) -> list[str]:
    """读取并校验单个 JSON 文件。

    Args:
        path: 待校验的文件路径。

    Returns:
        错误信息列表；空列表表示校验通过。
    """
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"读取文件失败: {exc}"]

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        return [
            f"JSON 解析失败: {exc.msg}（第 {exc.lineno} 行，第 {exc.colno} 列）"
        ]

    return validate_entry(data)


def _append_unique(path: Path, files: list[Path], seen: set[Path]) -> None:
    """将路径去重后追加到文件列表。

    Args:
        path: 待追加的文件路径。
        files: 已收集的文件列表。
        seen: 已收集文件的绝对路径集合。
    """
    resolved = path.resolve()
    if resolved not in seen:
        seen.add(resolved)
        files.append(path)


def expand_inputs(patterns: list[str]) -> tuple[list[Path], list[str]]:
    """展开输入参数中的通配符并收集待校验文件。

    Args:
        patterns: 命令行传入的文件路径或通配符模式列表。

    Returns:
        二元组：去重后的文件路径列表，以及输入错误信息列表。
    """
    files: list[Path] = []
    errors: list[str] = []
    seen: set[Path] = set()

    for pattern in patterns:
        literal_path = Path(pattern)
        if literal_path.exists():
            if literal_path.is_file():
                _append_unique(literal_path, files, seen)
            else:
                errors.append(f"不是文件: {pattern}")
            continue

        if any(char in pattern for char in WILDCARD_CHARS):
            matches = sorted(
                (Path(match) for match in glob.glob(pattern, recursive=True)),
                key=str,
            )
            matched_files = [path for path in matches if path.is_file()]
            if not matched_files:
                errors.append(f"未匹配到任何文件: {pattern}")
                continue
            for path in matched_files:
                _append_unique(path, files, seen)
            continue

        errors.append(f"文件不存在: {pattern}")

    return files, errors


def build_parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器。

    Returns:
        配置完成的 ArgumentParser 实例。
    """
    parser = argparse.ArgumentParser(
        description="校验知识条目 JSON 文件，支持单文件、多文件与通配符模式。"
    )
    parser.add_argument(
        "json_files",
        nargs="+",
        metavar="json_file",
        help="待校验的 JSON 文件路径或通配符模式，例如 'knowledge/**/*.json'",
    )
    return parser


def _write_report(stream: TextIO, lines: list[str]) -> None:
    """将校验报告写入指定输出流。

    Args:
        stream: 输出流，通常为 sys.stdout。
        lines: 报告文本行列表。
    """
    stream.write("\n".join(lines) + "\n")


def main(
    argv: list[str] | None = None,
    *,
    stdout: TextIO | None = None,
) -> int:
    """执行命令行校验流程并返回退出码。

    Args:
        argv: 命令行参数列表；为 None 时使用 sys.argv[1:]。
        stdout: 报告输出流；为 None 时使用 sys.stdout。

    Returns:
        校验全部通过返回 0，否则返回 1。
    """
    args = build_parser().parse_args(argv)
    output = stdout if stdout is not None else sys.stdout

    files, input_errors = expand_inputs(args.json_files)
    report_lines: list[str] = []
    for message in input_errors:
        report_lines.append(f"[FAIL] {message}")

    passed = 0
    failed = 0
    validation_error_count = 0

    for path in files:
        errors = validate_file(path)
        if errors:
            failed += 1
            validation_error_count += len(errors)
            report_lines.append(f"[FAIL] {path}")
            report_lines.extend(f"  - {error}" for error in errors)
        else:
            passed += 1
            report_lines.append(f"[PASS] {path}")

    total_errors = len(input_errors) + validation_error_count
    report_lines.append(
        f"汇总统计: 共 {len(files)} 个文件，通过 {passed} 个，"
        f"失败 {failed} 个，错误 {total_errors} 条"
    )
    _write_report(output, report_lines)

    return 1 if failed or input_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
