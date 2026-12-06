# 项目规则

1. Prompt：除非用户明确要求修改，严格按照官方版本执行，不自行修改、添加或删减。
2. 测评标准：除非用户明确要求修改，严格按照官方标准执行，不自行修改评测协议、成功判定或指标计算方式。
3. 提交：完成用户要求的项目改动后，及时将本次改动提交至 Git，提交信息应说明改动内容；推送按用户要求执行。
4. 图片历史处理：评测必须使用论文提供的图片历史处理代理及其策略。启动前确认所用 Codex 模式和模型服务的请求实际经过该代理；不得假定现有 MicuAPI 代理自动适用于 Codex user 模式。

## 复盘：官方补丁的误判

曾仅将 Cartographer 子模块与其上游提交比较，遗漏 SuperNav 官方仓库的 `SuperNav_v1_5/native/cartographer/patches/authoritative_odometry.patch` 和构建脚本，错误地将 authoritative odometry 判为非官方改动并回滚。官方 SuperNav 1.5 的 spatial-memory 配置使用 authoritative 模式，官方构建流程应用该补丁。今后判断官方代码或回滚前，必须同时追溯主仓库的官方配置、子模块引用、官方补丁及构建调用链；不能仅凭子模块工作区差异认定为非官方改动。
