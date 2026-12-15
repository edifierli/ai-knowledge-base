import type { Plugin } from "@opencode-ai/plugin"

const ARTICLES_JSON_PATTERN = /(?:^|\/)knowledge\/articles\/.+\.json$/

function isKnowledgeArticle(filePath: string): boolean {
  const normalized = filePath.replace(/\\/g, "/")
  return ARTICLES_JSON_PATTERN.test(normalized)
}

const ValidatePlugin: Plugin = async ({ $, worktree }) => {
  return {
    "tool.execute.after": async (input) => {
      if (input.tool !== "write" && input.tool !== "edit") return

      const args = input.args as
        | { file_path?: unknown; filePath?: unknown }
        | undefined
      const filePath =
        typeof args?.file_path === "string"
          ? args.file_path
          : typeof args?.filePath === "string"
            ? args.filePath
            : undefined

      if (!filePath || !isKnowledgeArticle(filePath)) return

      try {
        const result = await $`python3 hooks/validate_json.py ${filePath}`
          .cwd(worktree)
          .nothrow()

        if (result.exitCode !== 0) {
          const stderr = result.stderr.toString().trim()
          const stdout = result.stdout.toString().trim()
          console.warn(
            `[validate] ${filePath} 校验失败 (exit ${result.exitCode}):\n${stderr || stdout}`,
          )
        }
      } catch (error) {
        console.error(`[validate] 调用校验脚本失败: ${filePath}`, error)
      }
    },
  }
}

export default ValidatePlugin
