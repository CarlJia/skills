# 全局偏好设置

## 语言设置

- 回答语言：中文（简体）
- 代码和注释：中文
- 所有对话和输出均使用中文

## RTK

shell 命令输出在到达上下文前会由 RTK 自动压缩（git status/diff/log、测试、ls/grep 等），按平时命令照常执行，不需要手动加 `rtk` 前缀：

- 需要完整未截断输出时，用 `rtk bypass <命令>`（如 `rtk bypass git log --oneline -20`）。
- 若当前 harness 未启用 RTK hook，可显式调用 `rtk read` / `rtk grep` / `rtk find` / `rtk test <cmd>` 获取紧凑输出。
- 压缩输出会标明完整输出位置；报错、测试失败和 diff 内容不会被隐藏。
- 查看节省统计用 `rtk gain`，发现未覆盖的命令用 `rtk discover`。

## CodeGraph

项目里存在 `.codegraph/` 时，优先用 CodeGraph 查询代码结构与调用关系：

- 有 MCP 工具时调用 `codegraph_explore`（一次返回相关符号源码、调用路径和影响范围），不要先用 grep/Read 重复探索；信任图谱结果，不要用 grep 复核。
- 没有 MCP 工具的子代理或非 MCP harness，使用等价 CLI：`codegraph explore "<问题或符号名>"`；其他常用命令：`codegraph query`、`codegraph callers`、`codegraph callees`、`codegraph impact`、`codegraph status`。
- 若返回过期/⚠️提示，再直接 Read 提示中列出的文件。
- 项目未建索引时不要自行索引，可提示用户运行 `codegraph init`。
