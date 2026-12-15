"""对知识条目 JSON 文件进行 5 维度质量评分的命令行工具。

用法:
    python hooks/check_quality.py <json_file> [json_file2 ...]

支持单个文件、多个文件以及通配符模式（例如 ``knowledge/**/*.json``）。
每个文件按摘要质量、技术深度、格式规范、标签精度、空洞词检测五个维度评分，
总分 100 分，并给出 A/B/C 等级。存在 C 级文件或输入/解析错误时返回退出码 1，
否则返回 0。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

ALLOWED_STATUSES: tuple[str, ...] = ("draft", "review", "published", "archived")
TIMESTAMP_FIELDS: tuple[str, ...] = (
    "collected_at",
    "created_at",
    "updated_at",
    "published_at",
    "analyzed_at",
    "timestamp",
)

WILDCARD_CHARS = frozenset("*?[")
ID_PATTERN = re.compile(
    r"^(?P<source>[a-z][a-z0-9_]*(?:-[a-z0-9_]+)*)-"
    r"(?P<date>\d{8})-(?P<sequence>\d{3})$"
)

SUMMARY_MAX_SCORE = 25.0
DEPTH_MAX_SCORE = 25.0
FORMAT_MAX_SCORE = 20.0
TAG_MAX_SCORE = 15.0
BUZZWORD_MAX_SCORE = 15.0

MIN_SUMMARY_LENGTH = 20
FULL_SUMMARY_LENGTH = 50

TECH_KEYWORDS: tuple[str, ...] = (
    "ai",
    "llm",
    "agent",
    "rag",
    "mcp",
    "transformer",
    "prompt",
    "embedding",
    "inference",
    "fine-tuning",
    "multimodal",
    "benchmark",
    "open-source",
    "大模型",
    "智能体",
    "推理",
    "微调",
    "向量",
    "多模态",
    "知识库",
    "上下文",
    "检索增强",
    "模型",
    "算法",
    "框架",
    "开源",
)
_EN_KEYWORDS: tuple[str, ...] = tuple(
    keyword for keyword in TECH_KEYWORDS if keyword.isascii()
)
_ZH_KEYWORDS: tuple[str, ...] = tuple(
    keyword for keyword in TECH_KEYWORDS if not keyword.isascii()
)
_EN_KEYWORD_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(keyword) for keyword in _EN_KEYWORDS)
    + r")(?![a-z0-9])",
    re.IGNORECASE,
)

STANDARD_TAGS: frozenset[str] = frozenset(
    {
        "llm",
        "large-language-model",
        "generative-ai",
        "agent",
        "ai-agent",
        "multi-agent",
        "rag",
        "inference",
        "fine-tuning",
        "training",
        "multimodal",
        "vision",
        "speech",
        "embedding",
        "vector-database",
        "prompt-engineering",
        "mcp",
        "tool-use",
        "function-calling",
        "reasoning",
        "evaluation",
        "benchmark",
        "open-source",
        "framework",
        "orchestration",
        "workflow",
        "memory",
        "knowledge-base",
        "search",
        "coding-agent",
        "agent-skill",
        "chatbot",
        "automation",
        "deployment",
        "observability",
        "security",
        "safety",
        "alignment",
        "model",
        "transformer",
        "diffusion",
        "gpu",
        "quantization",
        "local-inference",
        "langgraph",
        "langchain",
        "openai",
        "chatgpt",
        "gpt",
        "anthropic",
        "deepseek",
        "qwen",
        "kimi",
        "glm",
        "gemini",
        "claude",
        "cursor",
        "copilot",
        "opencode",
        "codex",
        "visualization",
        "diagram",
        "code-analysis",
        "developer-tools",
        "multi-platform",
        "nlp",
        "computer-vision",
        "reinforcement-learning",
        "rlhf",
        "distillation",
        "serving",
        "vllm",
        "llama",
        "hugging-face",
        "pytorch",
        "python",
        "typescript",
        "api",
        "cli",
        "sdk",
        "plugin",
        "web",
        "database",
        "devops",
        "cloud",
        "edge",
        "robotics",
        "ai",
        "machine-learning",
        "deep-learning",
        "neural-network",
        "voice",
        "image-generation",
        "video-generation",
        "research",
        "paper",
        "tutorial",
        "news",
        "tool",
    }
)

CHINESE_BUZZWORDS: tuple[str, ...] = (
    "赋能",
    "抓手",
    "闭环",
    "打通",
    "全链路",
    "底层逻辑",
    "颗粒度",
    "对齐",
    "拉通",
    "沉淀",
    "强大的",
    "革命性的",
)
ENGLISH_BUZZWORDS: tuple[str, ...] = (
    "groundbreaking",
    "revolutionary",
    "game-changing",
    "cutting-edge",
    "disruptive",
    "world-class",
    "best-in-class",
    "next-generation",
    "unparalleled",
    "transformative",
    "seamless",
    "synergy",
    "empower",
    "holistic",
    "leverage",
)
_EN_BUZZWORD_PATTERN = re.compile(
    r"(?<![a-z])(?:"
    + "|".join(
        re.escape(word)
        for word in sorted(ENGLISH_BUZZWORDS, key=len, reverse=True)
    )
    + r")(?![a-z])",
    re.IGNORECASE,
)


@dataclass(slots=True, frozen=True)
class DimensionScore:
    """单个质量维度的评分结果。

    Attributes:
        name: 维度名称。
        score: 该维度实际得分。
        max_score: 该维度满分。
        detail: 评分依据说明。
    """

    name: str
    score: float
    max_score: float
    detail: str


@dataclass(slots=True, frozen=True)
class QualityReport:
    """单个知识条目的质量评分报告。

    Attributes:
        path: 被评分的 JSON 文件路径。
        dimensions: 各维度的评分结果。
        total_score: 加权总分，满分 100 分。
        grade: 质量等级 A/B/C。
        error: 输入或解析错误信息；正常评分时为 None。
    """

    path: Path
    dimensions: tuple[DimensionScore, ...]
    total_score: float
    grade: str
    error: str | None = None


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


def _is_valid_id(value: str) -> bool:
    """判断 ID 是否符合 ``{source}-{YYYYMMDD}-{NNN}`` 格式。

    Args:
        value: 待校验的 ID 字符串。

    Returns:
        格式与日期均合法时返回 True，否则返回 False。
    """
    match = ID_PATTERN.fullmatch(value)
    return match is not None and _is_valid_date(match.group("date"))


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


def _is_valid_timestamp(value: str) -> bool:
    """判断字符串是否为可解析的 ISO 8601 时间戳。

    Args:
        value: 待校验的时间字符串。

    Returns:
        可被解析为日期或日期时间时返回 True，否则返回 False。
    """
    text = value.strip()
    if not text:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _find_tech_keywords(text: str) -> list[str]:
    """查找摘要中出现的技术关键词。

    Args:
        text: 摘要文本。

    Returns:
        去重后的技术关键词列表，保持固定匹配顺序。
    """
    matched: list[str] = []
    seen: set[str] = set()

    for keyword in _ZH_KEYWORDS:
        if keyword in text and keyword not in seen:
            seen.add(keyword)
            matched.append(keyword)

    for match in _EN_KEYWORD_PATTERN.finditer(text):
        keyword = match.group(0).lower()
        if keyword not in seen:
            seen.add(keyword)
            matched.append(keyword)

    return matched


def _score_summary(data: dict[str, Any]) -> DimensionScore:
    """评估摘要质量：长度分档计分，技术关键词提供奖励分并封顶 25 分。

    长度 >= 50 字直接满分；长度在 20-49 字之间获得 15 分基本分，
    并可按技术关键词数量获得最多 10 分奖励；不足 20 字按比例获得少量分数。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        摘要质量维度得分。
    """
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return DimensionScore(
            name="摘要质量",
            score=0.0,
            max_score=SUMMARY_MAX_SCORE,
            detail="缺少摘要或摘要为空",
        )

    text = summary.strip()
    length = len(text)
    keywords = _find_tech_keywords(text)

    if length >= FULL_SUMMARY_LENGTH:
        score = SUMMARY_MAX_SCORE
        length_detail = f"长度 {length} 字（>=50，满分）"
        keyword_bonus_text = "关键词奖励已包含在满分中"
    elif length >= MIN_SUMMARY_LENGTH:
        base_score = 15.0
        bonus = min(10.0, 2.0 * len(keywords))
        score = min(SUMMARY_MAX_SCORE, round(base_score + bonus, 2))
        length_detail = f"长度 {length} 字（基本分 {base_score}/25）"
        keyword_bonus_text = f"关键词奖励 +{bonus:g}"
    else:
        base_score = round(10.0 * length / MIN_SUMMARY_LENGTH, 2)
        bonus = min(5.0, 2.0 * len(keywords))
        score = min(15.0, round(base_score + bonus, 2))
        length_detail = f"长度 {length} 字（不足 20 字，基础分 {base_score}）"
        keyword_bonus_text = f"关键词奖励 +{bonus:g}"

    if keywords:
        shown = "、".join(keywords[:5])
        if len(keywords) > 5:
            shown += f" 等 {len(keywords)} 个"
        keyword_detail = shown
    else:
        keyword_detail = "无"

    detail = (
        f"{length_detail}，技术关键词: {keyword_detail}"
        f"（{keyword_bonus_text}）"
    )
    return DimensionScore(
        name="摘要质量",
        score=score,
        max_score=SUMMARY_MAX_SCORE,
        detail=detail,
    )


def _score_depth(data: dict[str, Any]) -> DimensionScore:
    """评估技术深度：将文章 score 字段从 1-10 线性映射到 0-25。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        技术深度维度得分。
    """
    raw_score = data.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        return DimensionScore(
            name="技术深度",
            score=0.0,
            max_score=DEPTH_MAX_SCORE,
            detail="缺少 score 或 score 不是数字",
        )
    if not math.isfinite(raw_score):
        return DimensionScore(
            name="技术深度",
            score=0.0,
            max_score=DEPTH_MAX_SCORE,
            detail="score 不是有限数字",
        )

    clamped = min(10.0, max(1.0, float(raw_score)))
    mapped = round((clamped - 1.0) / 9.0 * DEPTH_MAX_SCORE, 2)
    detail = (
        f"score={raw_score}，限幅为 {clamped:g}/10 后"
        f"映射到 0-25 得 {mapped} 分"
    )
    return DimensionScore(
        name="技术深度",
        score=mapped,
        max_score=DEPTH_MAX_SCORE,
        detail=detail,
    )


def _check_timestamp(data: dict[str, Any]) -> tuple[str | None, bool]:
    """检查条目是否包含合法的时间戳字段。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        二元组：命中的时间戳字段名（未命中为 None）及是否合法。
    """
    for field in TIMESTAMP_FIELDS:
        if field not in data:
            continue
        value = data[field]
        if isinstance(value, str) and _is_valid_timestamp(value):
            return field, True
    return None, False


def _score_format(data: dict[str, Any]) -> DimensionScore:
    """评估格式规范：id、title、source_url、status、时间戳各 4 分。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        格式规范维度得分。
    """
    entry_id = data.get("id")
    title = data.get("title")
    source_url = data.get("source_url")
    status = data.get("status")
    timestamp_field, timestamp_ok = _check_timestamp(data)

    checks: list[tuple[str, bool]] = [
        ("id", isinstance(entry_id, str) and _is_valid_id(entry_id)),
        ("title", isinstance(title, str) and bool(title.strip())),
        (
            "source_url",
            isinstance(source_url, str) and _is_valid_url(source_url),
        ),
        (
            "status",
            isinstance(status, str) and status in ALLOWED_STATUSES,
        ),
        ("时间戳", timestamp_ok),
    ]
    failed = [name for name, passed in checks if not passed]
    passed_count = len(checks) - len(failed)
    score = float(passed_count * 4)

    if failed:
        detail = (
            f"{passed_count}/5 项通过，未通过: {', '.join(failed)}"
        )
    else:
        detail = f"5/5 项通过（时间戳字段: {timestamp_field}）"

    return DimensionScore(
        name="格式规范",
        score=score,
        max_score=FORMAT_MAX_SCORE,
        detail=detail,
    )


def _score_tags(data: dict[str, Any]) -> DimensionScore:
    """评估标签精度：1-3 个标准标签最佳，非标准标签按比例扣分。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        标签精度维度得分。
    """
    tags = data.get("tags")
    if not isinstance(tags, list) or not tags:
        return DimensionScore(
            name="标签精度",
            score=0.0,
            max_score=TAG_MAX_SCORE,
            detail="缺少 tags 或标签为空",
        )

    total = len(tags)
    valid_tags: list[str] = []
    invalid_tags: list[str] = []
    for tag in tags:
        if isinstance(tag, str) and tag in STANDARD_TAGS:
            valid_tags.append(tag)
        else:
            invalid_tags.append(repr(tag))

    if 1 <= total <= 3:
        count_factor = 1.0
    elif total <= 5:
        count_factor = 0.7
    else:
        count_factor = 0.4

    validity_ratio = len(valid_tags) / total
    score = round(TAG_MAX_SCORE * count_factor * validity_ratio, 2)

    detail = f"标签数 {total}，合法 {len(valid_tags)}/{total}"
    if invalid_tags:
        shown_invalid = ", ".join(invalid_tags[:5])
        if len(invalid_tags) > 5:
            shown_invalid += f" 等 {len(invalid_tags)} 个"
        detail += f"，非法标签: {shown_invalid}"

    return DimensionScore(
        name="标签精度",
        score=score,
        max_score=TAG_MAX_SCORE,
        detail=detail,
    )


def _collect_content_text(data: dict[str, Any]) -> str:
    """收集用于空洞词检测的主要内容文本。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        由标题、摘要、正文及要点拼接而成的文本。
    """
    parts: list[str] = []
    for field in ("title", "summary", "description", "content"):
        value = data.get(field)
        if isinstance(value, str):
            parts.append(value)

    key_points = data.get("key_points")
    if isinstance(key_points, list):
        parts.extend(item for item in key_points if isinstance(item, str))

    return "\n".join(parts)


def _score_buzzwords(data: dict[str, Any]) -> DimensionScore:
    """评估空洞词使用情况：每个命中的不同空洞词扣 5 分。

    Args:
        data: 已解析的知识条目字典。

    Returns:
        空洞词检测维度得分。
    """
    text = _collect_content_text(data)
    matched: list[str] = []

    for word in CHINESE_BUZZWORDS:
        if word in text:
            matched.append(word)

    for match in _EN_BUZZWORD_PATTERN.finditer(text):
        word = match.group(0).lower()
        if word not in matched:
            matched.append(word)

    deduction = min(BUZZWORD_MAX_SCORE, 5.0 * len(matched))
    score = BUZZWORD_MAX_SCORE - deduction

    if matched:
        shown = ", ".join(matched)
        detail = f"命中 {len(matched)} 个空洞词: {shown}（-{deduction:g}）"
    else:
        detail = "未命中空洞词"

    return DimensionScore(
        name="空洞词检测",
        score=score,
        max_score=BUZZWORD_MAX_SCORE,
        detail=detail,
    )


def grade_for_score(total_score: float) -> str:
    """根据总分计算质量等级。

    Args:
        total_score: 0-100 的总分。

    Returns:
        A（>=80）、B（>=60）或 C（<60）。
    """
    if total_score >= 80.0:
        return "A"
    if total_score >= 60.0:
        return "B"
    return "C"


def score_entry(data: Any, path: Path) -> QualityReport:
    """对单条知识条目数据执行 5 维度质量评分。

    Args:
        data: 已解析的 JSON 数据，通常为字典。
        path: 对应的 JSON 文件路径，用于写入报告。

    Returns:
        包含各维度得分、总分与等级的质量报告。
    """
    if not isinstance(data, dict):
        return QualityReport(
            path=path,
            dimensions=(),
            total_score=0.0,
            grade="C",
            error="顶层 JSON 必须是对象（dict）",
        )

    dimensions = (
        _score_summary(data),
        _score_depth(data),
        _score_format(data),
        _score_tags(data),
        _score_buzzwords(data),
    )
    total_score = round(sum(item.score for item in dimensions), 2)
    grade = grade_for_score(total_score)
    return QualityReport(
        path=path,
        dimensions=dimensions,
        total_score=total_score,
        grade=grade,
    )


def evaluate_file(path: Path) -> QualityReport:
    """读取并评分单个 JSON 文件。

    Args:
        path: 待评分的文件路径。

    Returns:
        质量评分报告；读取或解析失败时 error 字段包含错误信息。
    """
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return QualityReport(
            path=path,
            dimensions=(),
            total_score=0.0,
            grade="C",
            error=f"读取文件失败: {exc}",
        )

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        return QualityReport(
            path=path,
            dimensions=(),
            total_score=0.0,
            grade="C",
            error=(
                f"JSON 解析失败: {exc.msg}"
                f"（第 {exc.lineno} 行，第 {exc.colno} 列）"
            ),
        )

    return score_entry(data, path)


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
    """展开输入参数中的通配符并收集待评分文件。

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
        description="对知识条目 JSON 文件进行 5 维度质量评分并输出等级。"
    )
    parser.add_argument(
        "json_files",
        nargs="+",
        metavar="json_file",
        help="待评分的 JSON 文件路径或通配符模式，例如 'knowledge/**/*.json'",
    )
    return parser


def progress_bar(score: float, max_score: float, width: int = 20) -> str:
    """生成 ASCII 可视化进度条。

    Args:
        score: 当前得分。
        max_score: 满分，必须大于 0。
        width: 进度条字符宽度。

    Returns:
        形如 ``[##########----------]`` 的进度条字符串。
    """
    if max_score <= 0:
        ratio = 0.0
    else:
        ratio = min(1.0, max(0.0, score / max_score))
    filled = round(ratio * width)
    return f"[{'#' * filled}{'-' * (width - filled)}]"


def _format_report(report: QualityReport) -> list[str]:
    """将单个文件的评分报告格式化为文本行。

    Args:
        report: 质量评分报告。

    Returns:
        报告文本行列表。
    """
    if report.error is not None:
        return [f"[ERROR] {report.path}", f"  错误: {report.error}"]

    total_bar = progress_bar(report.total_score, 100.0)
    lines = [
        f"[{report.grade}] {report.path}",
        (
            f"  总分: {total_bar} {report.total_score:.2f}/100  "
            f"等级: {report.grade}"
        ),
    ]
    for dimension in report.dimensions:
        bar = progress_bar(dimension.score, dimension.max_score)
        lines.append(
            f"  {dimension.name}: {bar} "
            f"{dimension.score:.2f}/{dimension.max_score:.2f}  "
            f"{dimension.detail}"
        )
    return lines


def _write_report(stream: TextIO, lines: list[str]) -> None:
    """将评分报告写入指定输出流。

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
    """执行命令行评分流程并返回退出码。

    Args:
        argv: 命令行参数列表；为 None 时使用 sys.argv[1:]。
        stdout: 报告输出流；为 None 时使用 sys.stdout。

    Returns:
        存在 C 级文件或输入/解析错误时返回 1，否则返回 0。
    """
    args = build_parser().parse_args(argv)
    output = stdout if stdout is not None else sys.stdout

    files, input_errors = expand_inputs(args.json_files)
    report_lines: list[str] = []
    for message in input_errors:
        report_lines.append(f"[ERROR] {message}")

    grade_counts = {"A": 0, "B": 0, "C": 0}
    error_count = len(input_errors)

    for path in files:
        report = evaluate_file(path)
        report_lines.extend(_format_report(report))
        if report.error is not None:
            error_count += 1
        else:
            grade_counts[report.grade] += 1

    report_lines.append(
        f"汇总: 共 {len(files)} 个文件，A 级 {grade_counts['A']} 个，"
        f"B 级 {grade_counts['B']} 个，C 级 {grade_counts['C']} 个，"
        f"错误 {error_count} 个"
    )
    _write_report(output, report_lines)

    return 1 if grade_counts["C"] > 0 or error_count > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
