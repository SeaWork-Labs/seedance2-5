# 首次启动与统一设备码授权

本说明适用专用生产包 2.0.1。生成命令内部检查/刷新已有授权，可用时直接生成；设备码有界监控继续保留，领取完成后由当前模型任务继续原请求。生成、提示词、费用、会话、SSE、受控下载与任务恢复继续以 SKILL.md 为准。

## 环境与固定入口

使用宿主已有 Python 调用 `scripts/bootstrap.py`，或宿主已提供 sh/Bash 时使用 `sh scripts/run.sh`。不让用户选择操作系统，不打开可见终端，不在固定入口前另写安装程序。

以下为命令索引，不是需要逐条执行的启动步骤。正常生成直接调用生成命令，固定入口自动准备环境，无需先执行 --init 或 --auth-status。

```text
<启动入口> --type video --prompt "<本次用户原文>" --thread-id "<宿主会话ID>" --work-dir "<当前工作区绝对路径>"
<启动入口> --init
<启动入口> --auth-status
<启动入口> --login
<启动入口> --login-wait --login-request-id <login返回的requestId>
<启动入口> --login-wait --login-request-id <同一requestId> --login-wait-seconds 30
<启动入口> --login-status
<启动入口> --login-open
<启动入口> --login-cancel
<启动入口> --login --login-retry
<启动入口> --logout
```

- 最低 Python 3.11。已有 3.11+ 创建或复用当前用户的共享 `.venv`；已有合格 3.13 不降级。只在缺少可用解释器时准备运行时，不因为当前为 3.11 强制下载 3.13。
- 锁定依赖不升级。先尝试清华、阿里、华为既有镜像；解释器下载与 PyPI 依赖安装分阶段处理。原无窗口执行方式保留。
- `--init` 不登录、不生成，仅用于用户明确要求的环境检查；正常生成无需预先单独执行。stderr 的 environment_ready 只表示运行环境就绪。
- 申请/单次查询/重显/取消为短命令，login-wait 是默认最多 600 秒的监控命令，无本机监听、浏览器探测或回调进程；`--browser`、`--browsers` 不再提供。监控与生成长任务均由宿主保持生命周期。

## 授权与恢复

1. 用户要求生成时直接执行原生成命令：内部复用 authorization_status 查询/刷新已有身份，可用后在同一进程继续；只有返回 login_required 且未提交任务才进入设备授权。网络失败不转为重新登录。独立 --auth-status 保留给主动查询或排障，不作为每次生成的额外前置命令。
2. `--login` 返回链接、userCode、requestId、action.waitCommand 及有效期/间隔。先在用户可见的进度消息里展示链接和短码，由本人网页登录确认；不要以最终回复结束任务，也不要求用户再发“完成了”。网页仍不负责自动唤醒 App。
3. 展示后立即运行 action.waitCommand，用宿主真实提供的后台任务工具跟进至最终 JSON；没有后台工具时保持长命令，宿主窗口较短时使用 30 秒分段监控。监控内部复用 login-status 的 nextPollAt，正常等待不频繁发 HTTP，slow_down 按新间隔查询；拒绝、取消和过期停止。
4. 网络、HTTP 429/5xx 暂时失败保留原设备请求；下一次查询仍用原请求，不重新申请。HTTP 404/405 提示配套后端未支持，不改为本机回调。
5. 成功先保存私有凭证，再返回 authorized。保存失败保留原设备码，服务端在有效期内允许同一未刷新授权重领；不因响应丢失创建另一条授权记录。已刷新/撤销后旧码不再可重领。
6. `--login-open` 只展示原链接，`--login-cancel` 真正结束服务端等待。已进入签发时服务端返回 busy；已签发时先领取再由明确的退出请求撤销，不假报已取消或已退出。
7. 失败终态只有用户明确要求才能用 `--login --login-retry` 重新申请。重复普通 login 只返回原状态。
8. `--logout` 与结束等待不同，继续调用原 revoke 撤销当前 Skill 授权。

## 模型不得提前结束当前任务

- 先以可见的中间消息展示授权链接，再启动监控；不要把唯一链接只写到工具日志里。
- 能使用宿主原生后台执行时，必须拿到真实任务 ID 并持续读取结果。Bash/TaskOutput 只是当前官方 CLI 的工具实例，实际 SeaWork 端以真实工具列表和 schema 为准，不编造工具或字段。
- 使用 TaskOutput 时单次等待建议不超过 60 秒，返回 running 继续等同一任务；不要因为拿到后台 ID 就结束对话，也不要一边运行旧监控一边启动新监控。
- 没有后台工具时保持宿主长命令；必要时用 --login-wait-seconds 30 分段。awaiting_authorization + waitTimedOut=true 只表示分段结束，应在原有效期内监控原 requestId。
- 只有最终 status=authorized 才说明凭证已私有保存；不以命令任务 completed、网页 approved、用户口头确认或 stderr 日志代替。
- 之后按原请求继续：只登录/查能力不额外生成，原本要求生成则无需用户再回话，直接执行原生成命令，不额外重复 --auth-status；已有 taskId 则恢复该任务。继续前处理用户期间的取消、更改或撤回指令。
- 禁止用“等你授权好后告诉我，我再继续”作为正常等待流程。超时过期、拒绝、取消、不可恢复错误或宿主实际终止才结束，并准确说明原因。
- nohup、&、独立进程 PID 不能自行唤醒已经结束的模型；当前模型任务需持续等待宿主结果。不得把官方 CLI 有后台工具写成手机/网页云端已验收。

官方参考：后台命令、TaskOutput 与工具行为。文档仅说明该 CLI 的工具能力，不替代各 SeaWork 执行端实测。

## 监控实现与边界

- --login-wait-seconds 为 1～600 秒，默认 600。到期只结束本次监控窗口，不取消原设备授权、不续期；正在执行的单次 HTTP 查询仍受既有短超时约束。
- requestId 为原 deviceCode 对应的非凭证摘要，领取和清理私有码后继续保留，用于固定同一次授权。模型可使用 action.waitCommand，不能读取私有 deviceCode。--login-request-id 仅与 --login-wait 同用。
- 同一私有目录只允许一个监控，领取/取消仍使用原短操作锁，等待期间不持有该锁。用户取消后监控会读取到 canceled；请求被替换则报 WB_AUTH_REQUEST_CHANGED，不能把新请求凭证用于旧任务。
- 正常每秒最多检查本地状态；实际 Token HTTP 请求由原 nextPollAt 控制，不是每秒轮询服务端。
- 监控只校验/领取和保存凭证，不请求生成、上传、下载或其他业务 API。用户原请求保留在宿主任务上下文中，不另写一份后台付费任务队列。

## 状态

| CLI status | 意义与下一步 |
| --- | --- |
| login_required | 当前没有可用凭证，可开始设备授权 |
| awaiting_authorization | 链接仍有效；按 retryAfterSeconds/interval 查询，不重复申请 |
| awaiting_authorization + waitTimedOut=true | 本监控窗口结束，接续同一 requestId；不是完成授权或用户任务 |
| authorized | 凭证已保存或原有授权可用，继续用户原请求 |
| denied / canceled / expired | 原请求终止，需用户明确重试 |
| failed | 展示稳定错误，不自动切换其他授权方式 |

服务端 pending、approved、issuing、consumed、denied、canceled 是设备请求状态。approved 仅表示网页已同意；只有 Skill 保存凭证并返回 authorized 才算 CLI 登录完成。

## 私有状态、来源与环境

- 各安装实例的 `.qinghui-auth` 保存私有凭证与设备码等待状态，公共目录只保存索引与锁，绑定 API/Web/client_id 指纹。模型不直接读取或改写这些文件，不把它们放进聊天、SQLite、附件、资料库或 ZIP。
- 新流程不使用旧回调的 `.auth/current.json` 或浏览器偏好；升级后继续复用合法旧凭证，不主动删除用户数据。
- user_code 是本次授权短码，invite_ucode 是公开运营来源短码。链接可以携带两者，含义不同；邀请码只用于首次注册，不进入 Token 交换。
- 新版所有入口采用同一设备码方式，无需判断手机/网页/桌面。云端任务间凭证持久化尚待实际验证，不承诺一次授权覆盖全部云端任务。
- 后端和前端发布后再联调，复制脚本成功不等于 SkillHub 安装成功。本包不自动覆盖其他环境或其他渠道的安装包。

## 诊断与联合排障

诊断事件只写 stderr，stdout 继续输出一个业务 JSON；stderr 有阶段信息不表示命令失败，以最终 status 和退出码为准。不要逐条把安装或授权内部事件作为用户任务回复。

- 环境阶段：environment_creating、dependencies_installing、environment_ready、environment_failed。
- 1.0.16 生成内部检查完成后输出 stage=authorization_checked，只有 status 与 seconds，不含凭证；最终 timings.authCheckSeconds 单列该检查耗时。原 localTotalSeconds 仍为生成/恢复内部流程时间，不含授权检查、bootstrap、宿主调度或用户等待，两项不可当作后端纯生成耗时。
- 授权阶段统一为 stage=device_authorization；主要事件为 request_started、wait_started、wait_finished、credentials_saved、request_finished、poll_retryable_error、credential_save_failed。wait_finished 表示监控进程结束，仍须看最终 JSON status，不一定授权成功。
- requestId 是与后端授权记录 ID 对应的非凭证摘要，可关联服务端日志，不是 deviceCode 或 Token。正常等待不重复输出事件。
- 日志不包含 Token、私有/用户短码、完整授权链接、配置字典和异常正文；网络或保存失败只记稳定错误码及必要异常类型。
- 本地替身联调无需真实 Token。完整授权须先发布配套后端与网页，由用户本人登录确认，脚本自动领取保存；不要要求用户在聊天提供 Web/Skill Token、短信验证码或服务端签名密钥。

## 生产交付配置与验证边界

- API 根地址：`https://qhuiai.com/api/v1`；Web 根地址：`https://qhuiai.com`；充值入口：`https://qhuiai.com/home?openType=recharge`。根地址不包含首页路径或邀新片段。
- `QINGHUI_INVITE_CODE` 默认 `rJVKemXE`，对应生产推广链接 `https://www.qhuiai.com#rJVKemXE`，仅附加在设备授权网页链接的 `invite_ucode`，不提交到 Token 接口。环境变量优先于本机私有 `.env`，再使用脚本默认值；显式空值不携带短码。
- 环境准备、设备码授权、余额充值话术与 SSE 消费方式沿用本包既有规则；成品交付不执行本地宽高、比例、分辨率或时长探测。
- 发布包仅含运行所需 UTF-8 文本文件；不包含虚拟环境、缓存、凭证或个人生成文件。
- 设备码私有领取、重启复用、失效刷新、退出以及新用户来源归因，以实际账号在本环境的验证结果为准；未部署设备码接口时不要降级为本机回调。
- 充值链接要求完整 URL 同时作为可见文字与目标；客户端仍可能自动转换显示，Skill 无法保证客户端最终样式。

## 本包专用边界

本包用途、技能配置或固定模型、格式、参数及附件上限以 SKILL.md 和 capability-guide.md 为准。公开命令保留 scripts/auth_commands.py 内部封装；它提供 login-wait 及原短命令，并保留 logged_out、WB_DEVICE_NETWORK_ERROR 和 WB_AUTH_LOCAL_IO_ERROR 等既有状态/错误约定。各包保存自己的私有副本，已加入的新版清绘 Skill 由脚本协调共享，不由模型复制其它包的 .env。

## 同执行环境共享授权

- 本次同步 7 个清绘生产 Skill，仅验收 SeaWork 本机运行：同一系统用户、同一 API/Web/client_id 环境中的新版清绘 Skill 可以共享登录；测试与生产分开。手机、云端及不同电脑之间的共享不在本轮验收范围。
- Token 保存在各 Skill 的 `<Skill 根目录>/.qinghui-auth/<安装实例标识>/<环境指纹>/credentials.json`；安装标识由首次运行生成，位于 `.qinghui-auth/installation.json`，不能预置进发布 ZIP。已加入共享的 B 拥有自己的凭证副本，卸载 A 后 B 可继续使用。
- 公共目录为 `~/.qinghui/workbuddy/auth-index-v2/<环境指纹>/`，只保存 `registry.json` 和 `session.lock`；索引记录参与者位置、安装标识、非凭证会话标识与修订号，不保存 Token 或私有设备码。`QINGHUI_SHARED_AUTH_DIR` 仅覆盖索引根目录，必须为同用户私有绝对目录。
- B 第一次实际检查/使用授权时登记并保存副本，不自动向尚未运行的包分发凭证。约定流程为 A 登录 → B 成功复用一次 → 卸载 A → B 免登录。若 B 从未加入共享就卸载 A，允许 B 重新授权。
- 全部参与包卸载后，重新安装生成新的安装标识，残留公共索引不能恢复凭证；重装必须重新授权。旧进程不能重新创建已卸载安装实例的凭证。Python 共享环境和会话成品目录可以保留，无需为了测试再删除 `.qinghui`。
- 刷新、领取、退出使用同一环境的短操作进程锁。刷新同步到所有已加入且仍存在的私有副本；索引修订号保证同步中断时不能重放旧 Refresh Token。写入或权限失败明确报错，不假报已同步；正常等待本人确认不长期占锁。
- 同一次设备授权由索引指向某个仍存在的参与包，其私有 `device.json` 存放在该包安装目录，包含私有 deviceCode；其它包可接续同一请求。若该包在授权完成前卸载，原等待不保证接续，缺失时明确报告；本轮主要验收已成功授权后的共享。
- `--logout` 继续使用既有服务端撤销接口，并清空所有仍存在的参与者副本。退出或换号后旧进程报 `WB_AUTH_CHANGED`，安装实例变化报 `WB_AUTH_INSTALLATION_CHANGED`；不得自动给旧任务换号、重新生成或恢复旧凭证。
- 模型不得读取、打印、复制或修改 `.qinghui-auth` 中的私有文件，不得将其打包、作为附件或上传到云端。只使用发布的干净 ZIP 安装、分享；运行后目录不作为发布包。SQLite、成品目录与共享 Python 环境均不存登录 Token。
- 不导入旧公共 `auth-v1` 凭证或 `.env` 中的 Token；`.env` 仍可用于原有地址与运营配置。删除本地文件不等于服务端撤销旧授权。未升级包与独立清风 API Key 包不参与此版清绘共享。
- 网络、429/5xx、目录权限和格式错误继续明确报错，不清除凭证后假装未登录，不为排障自动新建授权或重复付费任务。授权状态、真实生成及 SeaWork 卸载行为须分开验收。

## 共享 Python 运行环境

- 只使用固定启动入口：宿主已有 Python 调用 scripts/bootstrap.py，或使用 sh scripts/run.sh。正常生成仍直接执行原命令，不额外先跑 --init。
- Python 最低 3.11。运行环境存放在当前用户的 ~/.qinghui/workbuddy/runtimes/<系统架构>/<Python版本与依赖标识>/.venv/，不放在 Skill 根目录。QINGHUI_SHARED_RUNTIME_DIR 可指定同用户的私有绝对根目录，参与共享的包必须一致。
- 启动器按操作系统、解释器架构/位数、Python 实现及主次版本、规范化锁定依赖和自检协议区分缓存。相同配置的已升级包复用同一环境，不同配置单独准备；Windows、macOS Intel/Apple 芯片和 Linux 不混用。
- 本包目录没有 .venv 是正常状态，不能因此让模型新建环境或报告环境未就绪；不要手动 pip install、uv add 或修改依赖，统一交由启动器处理。
- 启动器先核对完成标记并实际检查解释器和锁定依赖，合格直接复用；初始化时使用跨进程内核锁，等待者复查后复用。未完成或失败的安装不能被当作就绪，进程退出后锁自动释放。
- 首次升级可能需要准备一次新的共享环境；旧包内 .venv 不移动、不删除。之后第二个同配置包只检查复用。--init 的 reused=true 是复用检查结果，正常生成不要求额外执行它。
- 只共用解释器与依赖，各包始终以自己的根目录执行 -m scripts；显式传入 --work-dir 指定结果工作区，保留自己的固定模型、参数、会话和成品目录，不能运行其它包的 scripts。
- 已有共享登录凭证与本次运行环境目录独立，不因更新环境重新登录。初始化继续隐藏执行，不打开可见终端、不修改系统 Python；网络失败按环境错误说明，不清除授权或重复提交生成。

测试与生产登录凭证严格隔离；Python 缓存不保存 Token，系统、版本与依赖完全相同时可共用。


## 本轮生产共享授权与卸载重装验收

本轮只同步 7 个连接 qhuiai.com 的清绘 Skill。图片视频漫剧AI全能生成工坊（qfyq-draw__skillhub）连接清风并使用独立 API Key，本轮完整保留原样，不属于共享组。平台下载附带的版本、发布时间及安装元数据属于来源记录，保留原字节，不表示新版本已经发布。

1. 使用本次更新的包在 SeaWork 本机运行；首次升级需要本人完成一次新的生产授权，旧 `.env` 或 `auth-v1` Token 不自动导入。不要删除测试环境或其它服务的凭证目录。
2. 任意选择 A 只完成登录，不生成；另选一个生产 Skill B 只查询登录状态。预期 B 返回 authorized，不出现新授权链接，并复用相同 Python 环境。B 需要实际运行一次才算加入共享。
3. 命令结束后只卸载 A，新开会话再次查询 B，预期仍 authorized；可选按 B 用途生成一份成品，真实生产生成按账号规则计费。
4. 其它新版清绘 Skill 依次实际使用后可加入同一共享组。刷新同步到已加入的安装实例，任意一个主动退出会撤销该生产共享组的授权；测试环境和独立清风包不受此组退出影响。
5. 停止运行中的命令，卸载全部已加入的生产共享包，保留 `.qinghui`、Python 缓存与成品；重装任意一个，只查状态应为 login_required，明确登录后出现新的本人授权链接。
6. 本轮不覆盖 B 从未运行就卸载唯一凭证持有者的情况，此时允许重新授权；不验收手机或云端共享。打包、分享与上传只使用干净发布包，不包含运行后的 `.qinghui-auth`。

包名与业务约束保持原值；本轮不改后端、SQL、计费、生产配置或同事的生成逻辑。离线检查不能替代真实生产授权、生成、更新与卸载验收；不因本地完成而声称 SkillHub 已更新。
