---
name: commit-helper
description: 生成符合 Conventional Commits 规范的 git 提交信息。当用户要求提交代码、写 commit message 或整理变更说明时使用。
---

# 提交信息助手

1. 运行 `git diff --staged` 与 `git log --oneline -5` 了解变更与既有风格。
2. 生成提交信息:
   - 标题: `type(scope): 摘要`(type: feat/fix/docs/refactor/test/chore)
   - 正文: 说明动机与影响, 每行不超过 72 字符
3. 只描述已发生的变更, 不要臆造未实现的内容。
