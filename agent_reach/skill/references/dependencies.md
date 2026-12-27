# 按任务确认依赖

已挂载的 Agent Reach MCP 覆盖任务时直接使用。以下只说明本地路径，不要求预装所有程序。Skill Flow 不参与运行。先用 `agent-reach doctor --text` 查本机，离线结果无法证明当前登录或配套技能已加载。

| 任务 | 实际调用 | 缺失时 |
|---|---|---|
| 本地渠道 | Python ≥3.10 环境中的 agent-reach CLI，随包安装 requests、loguru、PyYAML 和 yt-dlp | 主命令缺失时仍可用已覆盖的 MCP 或公开网页，说明未取得的部分 |
| GitHub 搜索和读取 | GitHub CLI（`gh`）调用 gh api | 缺失时仍可尝试 GitHub REST API，受公开访问和限流约束 |
| 小红书、Reddit、X 站内动作及 B 站字幕的 Ego 路径 | ego-browser 程序和可用的 Ego 浏览器；内置后端直接调用 nodejs 子命令，不依赖 ego-browser-use 技能 | 程序缺失只影响 Ego 路径。若已返回 NEED_LOGIN，停在同一 profile 等本人登录确认 |
| OpenCLI 站内动作 | OpenCLI、Node、专用 Chromium 浏览器和 Bridge。程序版本规则见 doctor | 缺失不影响 Ego 或公开读取。需要登录时仅请本人在该专用窗口处理 |
| 小红书视频转写 | 按 ego-browser-use 技能操作 Ego，在授权下获取原媒体；remio CLI 的 read_file 转写。remio 技能提供使用说明，不能替代 CLI，也不是执行命令的前提 | 无浏览器技能或程序时说明无法按此流程取源；无 remio CLI 时说明无法按此流程转写。已有授权媒体可直接转写。文案仍可单独读取 |
| B 站原生动作、BOSS 招聘 | 分别用 bili-cli（bili）和 boss-agent-cli（boss），BOSS 还需浏览器 | 只报告对应原生路径缺口 |
| YouTube 与小宇宙转写 | ffmpeg，分别需要可用 Whisper 服务配置和 Groq 配置 | 无法按该路径转写，已有字幕仍可独立读取 |

程序存在不代表服务可用。只按实际失败路径提示，未验证时不推断登录状态，不自行安装、升级、切换账号或绕过验证。
