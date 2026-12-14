# 有 Memory vs 无 Memory：AI 生成代码差异对比

以本项目「AI 知识库助手」为背景：**有 Memory** 指 AI 在生成代码前读取了 `AGENTS.md` 等项目约定；**无 Memory** 指 AI 仅根据当前这一句 Prompt 作答。同样的需求（例如"写一个获取 GitHub 仓库信息的函数"），两种情况下产出往往明显不同。

## 五维对比

| 维度 | 有 Memory | 无 Memory | 主要影响 |
| --- | --- | --- | --- |
| **命名风格** | 遵循 `snake_case`，如 `fetch_repo_info`、`stargazers_count`、`GITHUB_API_BASE`，与项目既有模块保持一致 | 可能给出 `fetchRepoInfo`、`starCount`，或中英文混拼、同文件内多种风格并存 | 有 Memory 时代码可直接融入现有代码库；无 Memory 时需要额外改名和统一风格，跨文件阅读成本上升 |
| **docstring** | 使用 Google 风格，包含 `Args`、`Returns`、`Raises`，并解释边界条件（如描述可能为 `None`） | 常常没有 docstring，或只有 `# 获取仓库信息` 这类随意注释；参数含义需要读实现才能推断 | 有 Memory 时接口自解释，便于生成文档和后续维护；无 Memory 时调用方容易误用，交接成本高 |
| **日志方式** | 模块级 `logger = logging.getLogger(__name__)`，用 `logger.info` / `logger.warning` 记录上下文与重试信息 | 习惯性使用 `print()` 输出调试信息，日志无级别、无模块来源、无法统一采集 | 有 Memory 时日志可分级、可过滤、可接入监控；无 Memory 时生产环境排查困难，且违反项目红线 |
| **错误处理** | 区分 `HTTPError`、`URLError`、`TimeoutError`、`JSONDecodeError`，转换为自定义 `GitHubAPIError`，404 单独提示，`5xx`/超时做有限退避重试 | 常见 `try: ... except: pass`、只捕获 `Exception` 后打印，或完全不处理网络异常 | 有 Memory 时失败可定位、可重试、不吞错；无 Memory 时故障被静默掩盖，容易产生"看似成功"的脏数据 |
| **文件位置** | 按项目结构放到 `utils/github_api.py`（通用工具）或 `src/collectors/`（采集器），并补充 `__init__.py`、测试与配置 | 可能直接丢在根目录，命名成 `github.py`、`test.py`、`new_file.py`，与既有目录职责冲突 | 有 Memory 时模块边界清晰，导入路径稳定；无 Memory 时目录逐渐失控，重复实现和循环依赖增多 |

## 结论

Memory 的价值不在于让模型"更聪明"，而在于**压缩模型的自由发挥空间**：命名、文档、日志、异常、目录这些决策，如果没有被显式约定，模型每次都会重新猜一遍，而猜的结果通常彼此不一致。无 Memory 的产出未必不能运行，但它把成本从"写代码"转移到了"读代码、改风格、补测试、查故障"上，而且这些成本会随着文件数量增加而放大。反之，有 Memory 时，AI 生成的第一版代码就更接近可合并状态，Review 只需要关注业务逻辑本身。因此，本项目把关键约定固化在 `AGENTS.md` 中，并配合 `ruff`、类型检查和测试形成可验证的闭环——Memory 负责"对齐意图"，工具链负责"验证结果"，两者缺一不可。
