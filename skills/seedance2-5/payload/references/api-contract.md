# Skill 精简接口契约

API 基础路径由 `QINGHUI_API_BASE_URL` 配置，默认以 `/api/v1` 结尾。

本包生产默认值：`QINGHUI_API_BASE_URL=https://qhuiai.com/api/v1`、`QINGHUI_WEB_BASE_URL=https://qhuiai.com`；公共客户端 ID 仍为 `qinghui-workbuddy-skill`，不因平台商品名改变。旧域名 `www.qinghuiart.com` 会重定向，不能替代当前 API 基础地址。其他环境的 Token 不可沿用到本环境，必须重新授权；服务端签名密钥不在本包配置。发布时排除 `.env`、`.venv` 和整个 `.qinghui-auth` 运行状态目录，不要转发个人凭证或其他电脑的虚拟环境。

## 通用接入与兼容命名

本接口承载清绘 Agent Skill 的授权、会话、附件和任务能力，最初从 SeaWork 接入演进。`/workbuddy`、`workbuddyConversationId`、`WB_` 错误码及 `HB_WORKBUDDY_*` 配置均保留为兼容协议标识，不代表新平台已完成适配。本目录仍是 SeaWork 平台 Skill，不直接视为 Codex/ChatGPT 安装包。

后续平台适配复用现有接口和五张表，不另建平台专用生成链路。当前公共 `client_id` 仍须与服务端配置一致，不能自行改名；各平台独立保存凭证与本地状态。新平台的 `threadId` 使用稳定的 `<platform>:<宿主会话ID>`（总长不超过 191 字符），已有 SeaWork 标识不变。此前缀只用于避免会话混用，不用于认证平台身份；具体宿主标识来源和运行能力在对应平台适配时验证。

Skill 打开网页使用 `QINGHUI_WEB_BASE_URL`；后端兼容旧水印协议页地址使用独立的 `HB_WORKBUDDY_WEB_BASE_URL`。两者应指向同一环境的清绘 Web 根地址，不带 `/home`；不复用原有邀新配置 `HB_USER_INVITE_BASE_URL`。

## 授权

### 新用户运营邀新来源

- `QINGHUI_INVITE_CODE` 默认 `rJVKemXE`，对应生产环境 SeaWork 推广链接 `https://www.qhuiai.com#rJVKemXE`。只配置短码，保留大小写；进程环境变量优先于私有 `.env`，再使用脚本默认值，显式空值表示不携带。
- `--login` 申请 `POST /workbuddy/oauth/device/code`，用户打开 `/workbuddy/device?user_code=<公开短码>`。短码非空时只在该网页链接追加 `invite_ucode`，不提交到 Token 接口，也不代替 `userCode`。不得改为先打开邀新首页，不得改客户端 ID，不得降级为本机回调。
- Web 授权页需要在登录前读取、暂存该参数，再通过已有 `POST /api/v1/hb/user/login` 或微信扫码首次绑定手机号的 `POST /api/v1/hb/user/wechat/mp/bind-phone` 传给后端。该前端接入未发布时，仅更新 Skill 不会自动完成来源归因。
- 后端只在首次注册时解析短码并记录运营推广来源；已有用户登录不改写来源，Token 交换、刷新和后续生成请求不携带该参数。短码属于公开渠道标识，不是密钥或可信平台身份凭证。
- 短码无效、过期或已删除时，显示网页现有登录错误，由维护人员修正配置；不要自动删码重试注册，避免将失败伪装为自然注册。推广链接重新生成后需要同步短码，本包仅使用上述生产环境短码，不与其他环境混用。

### 设备码授权、刷新与撤销

- `POST SeaWork/oauth/device/code`：申请一次设备授权。请求体为 `{clientId}`。成功 data 含私有 `deviceCode`、公开 `userCode`、`verificationUriComplete`、`expiresIn`、`interval`。`deviceCode` 只写入本 Skill 的 `.auth/device.json`。
- 展示前校验完整链接的协议、域名、路径 `/workbuddy/device` 与 `user_code` 一致，且属于当前 Web 根地址。有效期和查询间隔以服务端返回值为准。
- `POST SeaWork/oauth/token`：领取时 `grantType` 为 `urn:ietf:params:oauth:grant-type:device_code`；刷新时 `grantType` 为 `refresh_token`。刷新成功后同时保存新的 Access/Refresh Token。
- `POST SeaWork/oauth/device/cancel`：只取消等待，不撤销已有正式授权。
- `POST SeaWork/oauth/revoke`：仅用户明确退出时撤销当前正式授权。
- `GET SeaWork/me`：用 Skill Access Token 验证已有登录。

Access Token 默认两小时；Refresh Token 默认三十天且每次刷新都会轮换。明确 401 时最多刷新一次并重发原请求一次。设备接口返回 404/405 时提示当前服务未部署设备码授权，不降级为本机回调。网页确认由清绘页面完成，Skill 不调用 confirm，不索取 Web Token、密码或验证码。

## 会话与画板

- `GET SeaWork/threads/{threadId}/conversations`
- `POST SeaWork/threads/{threadId}/conversations`
- `PUT SeaWork/threads/{threadId}/active-conversation`
- `PATCH SeaWork/conversations/{mappingId}`
- 复用 `POST insert/hb/project` 创建专属画板。
- 复用 `POST get/hb/project/detail` 验证画板仍存在。

## 上传与生成

- `GET SeaWork/capabilities`：每个模型的 `defaults` 与后端生成补值共用同一来源；参数含义与 `/chat/stream/new` 相同，缺省字段不代表固定默认值。

- `POST SeaWork/uploads`：multipart 字段 `file`。
- `POST chat/stream/new/sse`：必须包含唯一 `clientRequestId`、`workbuddyConversationId`、`hbProjectId`。本包固定 `type=video`，并在参数展开后写入 `model=Seedance-2.5`。模板配置 id `2085724507459350529` 只用于对照后台记录，不放进请求，也不传 `skillsConfigId`。用户未写明的尺寸、清晰度和时长不传，由服务端按该模型的 `default_config` 补齐。

生成使用文案与资源双步 SSE。第一段 `completed` 仅含说明文案，不代表整笔成功；最终 `result` 为受控任务结果，`error` 为失败，`done` 仅表示流结束。Agent 幂等重放可返回 JSON/HTTP 202；202 表示原任务仍在处理，转入任务轮询，不能再次提交新任务。

## 任务

- `GET SeaWork/tasks/{taskId}`
- `GET SeaWork/tasks/{taskId}/result`
- `GET SeaWork/tasks/{taskId}/download`：媒体任务的受控 ZIP 下载，必须携带 Access Token。
- `POST SeaWork/tasks/{taskId}/cancel`

状态：`accepted`、`generating`、`succeeded`、`failed`、`cancel_requested`、`canceled`。

任务查询/结果新增 `generationParameters`（最终采用的 type/model/question/size/time 等，不含附件签名）、`startedAt`、`finishedAt`。完成任务的 `timings.backendSeconds` 由任务开始/结束时间计算，包含后端处理，不等同纯模型推理耗时。旧任务无快照时返回空参数，不猜测补值。

下载响应新增 `Server-Timing`：`manifest` 为归属/清单校验，`prepare` 为会员水印/导出转码准备，`pack` 为服务端拉取媒体与打包，单位毫秒。Skill 转为 `serverManifestSeconds/serverPrepareSeconds/serverPackSeconds`；`downloadSeconds` 包含服务端准备与网络传输，不能重复累加。`extractSeconds` 是本地解包，`localTotalSeconds` 只指生成/恢复内部流程，不含 bootstrap、前置 authCheckSeconds、用户授权等待或宿主调度（恢复调用不是原任务总耗时）。所有计时均不包含 SeaWork 模型后续思考与回复时间。

Skill `files` 直接返回解包后的媒体，`archives` 保留 ZIP。交付不执行本地成品宽高、比例、分辨率或时长检测，不返回 `media`、`inspectSeconds` 或缺少探测工具的提示。`verification` 仅比较显式请求与后端 `generationParameters`：`checkedFields` 是实际比对的参数字段数，状态为 `checked`、`mismatch` 或无可比参数时的 `not_available`。只有 `WB_REQUEST_PARAMETER_MISMATCH` 需要说明具体差异，不自动再生成；不向用户补报本地核验状态，不把请求或后端参数说成成品实测值。

图片、视频、音频的 result 保留受控 `downloadPath`，新增公开 `metadata`、受控 `artifacts` 及独立错误，不返回源站签名地址。文本结果沿用正文契约。2.0.0 下载自动按当前套餐处理水印，遇旧确认拦截只报告需更新服务并按原任务恢复。

## 2.0.0 启动、授权监控与历史引用

生成入口内部校验/刷新凭证，正常生成无需单独 --init 或 --auth-status。--login-wait --login-request-id <requestId> 只监控领取，窗口为 1～600 秒；宿主先展示链接，再实际等待最终 JSON，authorized 后继续原请求。网络失败不换码，任务不确定只恢复原 taskId。

历史原图与本轮参考通过可重复 --attachment 显式上传，受本包原有类型、数量和 3000 字限制；不增加输入接口、附件角色字段或后台队列。后端已有 auth_source=SeaWork 分支减少重复判断，脚本不另建意图接口。此处只对齐运行包，目标后端需包含既有配套实现。

## 2026-11-03 自动水印与账号素材设置

后端及本包已完成代码适配，须发布到目标环境后再做实际联调。

- SeaWork 图片/视频下载不再受 `resource_loaded` 二次水印确认阻断，不写入已确认状态，也不改用户的 Web 去水印选择。
- 下载时按当前绑定 Key 的有效套餐决定会员身份：会员默认无水印，非会员有水印；复用既有图片叠水印、视频导出和 ZIP 归属校验。
- 套餐查询失败返回 `WB_MEMBERSHIP_UNAVAILABLE`，不把失败当作非会员；恢复原 taskId 下载，不创建第二笔付费生成。
- 视频按当前授权账号 `agree_video_model_protocol` 决定 `auto_check_material`，新用户默认 0/关闭，已开启账号仍开启，不弹确认、不修改用户设置。该字段由服务端读取后写入第三方 Agent 上游请求，Skill 不自行补写。
- 普通 Web 下载仍按原有会员加 `remove_watermark` 规则，素材参数亦不受第三方分支影响；Web 旧水印页面及确认接口保留兼容，不要求前端新增页面。

### 下载状态响应头

| 响应头 | 含义 |
| --- | --- |
| `X-Qinghui-Media-Type` | 本次成品类型：image/video/audio |
| `X-Qinghui-Has-Active-Package` | 图片/视频当前套餐身份，1 会员 / 0 非会员；音频不查询、不返回 |
| `X-Qinghui-Watermark-Applied` | 本次导出实际水印结果，1 有 / 0 无；音频为 0 |
| `Server-Timing` | 沿用已有 manifest/prepare/pack 毫秒计时 |

Skill 将完整、有效的响应头转换为 `deliveryPolicy`。仅非会员且实际携带水印时附 `notices`，图片原文为“当前为非会员，生成图片将携带水印，开通清绘会员即可一键去水印。”视频替换为“生成视频”。缺少或非法的状态字段不被当作 false，不额外查询账号详情，不假设身份。

### 发布和验收清单

1. 发布本轮后端与本包；原数据库默认值保留，无须补跑 SQL。
2. 会员/非会员首次下载均不再跳水印确认页；会员无水印，非会员有水印且有固定提示。
3. 会员曾手动开启 Web 水印时，Agent 仍按新规则无水印，Web 原规则保持；换 Key、套餐到期或开通后以本次下载状态为准。
4. 新账号素材开关为 0，已有账号开为 1、关为 0，均按保存值透传，不改原提示词、模型、尺寸与时长。
5. 音频、文本不出现图片水印提示；老后端无状态头时不编造会员身份；会员查询失败、下载失败只恢复原任务。
6. 保留跨账号/被删除资源限制、计费幂等、取消和 Web 原有行为。授权仍须本人在浏览器中完成。


## 视频尾帧契约（沿用既有后端）

上游资源步顶层有 `last_frame_url` 时，旧 JSON 和 SSE 两个 Agent 入口会将其归档到现有 images，并随任务 result_json 保存尾帧引用。无须新增表或 SQL；尾帧不成为新成品历史、不替换主视频 fileId、不重复投放画布。未提供尾帧的模型和旧任务保持原有结果。

成功任务的 `data.result` 示例：

```json
{"mediaType":"video","downloadPath":"SeaWork/tasks/<taskId>/download","last_frame_url":"SeaWork/tasks/<taskId>/download?artifact=last_frame"}
```

- `GET SeaWork/tasks/{taskId}/download` 的 `artifact` 缺省为 `primary`，返回原 ZIP，行为不变。
- `artifact=last_frame` 返回 `image/png` 二进制，必须本人有效 Access Token、成功的视频任务、本人尚有效的主成品历史及服务端尾帧归档引用。客户端不能传 fileId 或外部 URL。继承图片会员水印策略，套餐判断失败明确返回错误；Web 原下载不变。
- 受控 `last_frame_url` 是 API 基础地址下的相对路径，不是可公开访问的存储链接；它既不是生成请求参数，也不代表下次请求会自动引用此图。
- 资源不存在返回 404 / `WB_LAST_FRAME_UNAVAILABLE`，导出临时失败返回 503 / 同一错误码。上游图归档失败时只在成功视频结果附 `lastFrameError=WB_LAST_FRAME_UNAVAILABLE`，不把视频任务改成失败。归档只接受公网直达 http(s) 图片，拒绝内网、重定向和超过图片归档限制的响应；不抽帧、不再次请求生成。
- CLI `files`/`archives` 仍是主视频；另有 `lastFrameFile`（本地 PNG）、`lastFrameDeliveryPolicy` 和 `timings.lastFrameDownloadSeconds`。尾帧下载失败时返回 `lastFrameError` 对象，主视频照常交付，`--resume <原taskId>` 可恢复已有归档图下载；归档本身失败时无法通过重复下载补造尾帧。
- 首次 SSE、旧 JSON、幂等重放和 `GET .../result` 返回相同受控尾帧引用。部署前先更新后端再安装本包；旧后端不返回字段时不触发额外尾帧请求。上游模型是否返回尾帧、真实导出与会员水印仍需环境联调。


## 统一业务扩展与资源清单（沿用既有后端）

目的：后续普通公开数据加到 `metadata`，视频片段、封面、音频等加到 `artifacts`；SeaWork 无需按每个新业务字段增加映射。只作用于第三方 Agent 分支，普通 Web、原主成品选择、计费、上下文与生成规则不变。

上游资源步最终 JSON 在原 `type/order/url` 等字段同级提供：

```json
{
  "type": 2,
  "order": "2",
  "url": "https://storage.example/main.mp4",
  "metadata": {"newBusinessField": {"value": 1}, "clipCount": 2},
  "artifacts": [
    {"role": "clip", "mediaType": "video", "url": "https://storage.example/clip1.mp4"},
    {"role": "clip", "mediaType": "video", "url": "https://storage.example/clip2.mp4"}
  ]
}
```

- 上例 URL 为格式占位。原主成品照旧由 `url` 交付，清单只列额外资源，不能把同一个主文件重复列入。未知顶层 `t...url` 不自动识别、不递归扫描 URL；上游负责人将其数组映射成上述清单一次，之后增加同类片段不再改 SeaWork。
- `metadata` 必须是公开 JSON 对象，最多 32 KiB、嵌套不超过 8 层，支持数组。上游不得放凭证、账号/余额/账单、内部文件 ID、源站或签名地址；后端另过滤相关键和 URL 值，不能把过滤器当作任意内部响应的公开许可。资源放 artifacts。无效对象只报 `metadataError=WB_RESULT_METADATA_INVALID`，不影响主任务成功。
- `artifacts` 最多 20 个附属项，顺序保留；每项 `mediaType` 必填 image/video/audio，`url` 必填公网直达 http(s) 地址；`role` 可省略为 attachment，规则为小写字母开头、随后小写字母/数字/下划线/短横线，总长最多 32，不能使用 primary。上游无需提供 id/fileId，服务端不会信任其引用。
- 资源只归档到既有 images 和任务 result_json，不新增成品历史、画布投放或生成。请求前校验实际 DNS 公网地址，拒绝重定向、类型不符和超过既有媒体大小上限。图片仍走格式校验；失败项独立返回 `artifactErrors`，其他项按序交付。归档失败未保存文件时，恢复下载不能补造资源。
- 当前文本结果只支持 metadata，没有主媒体历史的文本任务不能挂附属媒体；返回 manifest 错误，不旁路下载。图片、视频、音频可携带不同媒体类型的附属资源。

成功媒体任务的 `data.result` 保留旧 downloadPath/last_frame_url，再增加：

```json
{
  "mediaType": "video",
  "downloadPath": "SeaWork/tasks/<taskId>/download",
  "metadata": {"clipCount": 2},
  "artifacts": [
    {"id": "primary", "role": "primary", "mediaType": "video", "downloadPath": "SeaWork/tasks/<taskId>/download"},
    {"id": "resource_1", "role": "clip", "mediaType": "video", "downloadPath": "SeaWork/tasks/<taskId>/download?artifact=resource_1"},
    {"id": "resource_2", "role": "clip", "mediaType": "video", "downloadPath": "SeaWork/tasks/<taskId>/download?artifact=resource_2"}
  ]
}
```

- id 为服务端按上游位置生成的 `resource_N`，失败项可能留号；primary 固定为原主成品，旧视频尾帧有归档时为 last_frame，仍支持原 last_frame_url。公开清单无内部 fileId 或源站 URL。
- `GET SeaWork/tasks/{taskId}/download?artifact=resource_N` 返回该资源的 ZIP，需本人成功任务、未删除的本人主成品历史、该任务内的归档项。按每项真实媒体类型复用会员策略/图片视频导出器，音频不加水印；会员查询失败明确报错，客户端不能传任意 fileId/URL。未知资源 404，导出失败 503，均为 WB_RESULT_ARTIFACT_UNAVAILABLE。
- CLI `artifacts` 含每项 id/role/mediaType/files，ZIP 项另含 archives；下载有可信状态时附 deliveryPolicy。primary/旧尾帧只下载一次；顶层主 files/archives、lastFrameFile 等保留。metadata 原样保留公开对象，附属失败不推翻主 completed，不重复扣费。
- 首次 JSON、SSE、幂等重放和 result 恢复共用同一出口；恢复只使用原 taskId。更新后端后安装本包，旧后端无清单继续原交付；旧任务不会凭空补齐本次新增资源。无 SQL，无前端改动。

## 本地共享授权存储

本版接口和生产业务参数不变。Token 与私有设备码仅保存在各参与包安装目录，公共 auth-index-v2 只记录位置、安装标识和修订信息；已加入的包共享刷新与退出。全部参与包卸载后重装必须重新授权，旧 .env/auth-v1 Token 不自动导入。共享 Python 不保存登录凭证，完整测试步骤见 startup-authorization.md。
