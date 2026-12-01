# 错误处理

- `WB_AUTH_REQUIRED` / `WB_AUTH_EXPIRED` / `WB_AUTH_REVOKED`：按 `startup-authorization.md` 执行 `--login` 申请设备码链接，向用户展示 `action.url` 和 `userCode`；不要在聊天中索要 Token，不要选择浏览器或监听 localhost。
- `WB_DEVICE_PENDING`：继续按 interval 查询原请求。`WB_DEVICE_SLOW_DOWN`：采用服务端 interval，不紧密查询。
- `WB_DEVICE_DENIED` / `WB_DEVICE_CANCELED` / `WB_DEVICE_EXPIRED` / `WB_DEVICE_NOT_SUPPORTED`：停止自动换码。接口未部署时明确提示，不降级为本机回调。仅用户明确要求后使用 `--login --login-retry`。
- `WB_DEVICE_NETWORK_ERROR` 以及 HTTP 429、可恢复 5xx：保留已有凭证和原设备请求，稍后查询，不要当成未登录。
- `WB_AUTH_CREDENTIAL_SAVE_FAILED`：原请求仍可在有效期内查询恢复，不要重新申请。
- `WB_AUTH_BUSY` / `WB_AUTH_LOCAL_IO_ERROR`：等待或检查本 Skill 私有目录权限，不重建授权。
- `WB_AUTH_INTERNAL_COMMAND`：使用公开登录入口，不能直接运行 `scripts.auth`。
- `WB_AUTH_NOT_WAITING`：没有可重显的有效链接，先查状态；不能在取消或退出后继续使用旧链接。
- `WB_PROJECT_RECREATED`：重新执行原生成命令；Skill 会先重建当前会话画板。尚未创建服务端任务，不会重复扣费。
- `WB_UPLOAD_INVALID` / `WB_UPLOAD_FORBIDDEN`：检查附件格式、大小和当前账号归属，重新上传后使用新的 taskId。
- `WB_MODEL_UNAVAILABLE`：查询 capabilities，提示当前类型暂无可用模型。
- `WB_IDEMPOTENCY_CONFLICT`：本地错误地复用了 taskId；不得覆盖或修改原任务，生成新任务必须使用新 UUID。
- `WB_RESULT_NOT_READY`：继续查询原 taskId。
- `WB_INVALID_PARAMETER`：提示词为空或超过 3000 字、生成类型或固定模型不符、附件格式/数量超出本包上限、显式参数冲突或扩展参数覆盖受保护字段；按 SKILL.md 的专用限制修正，不能静默改类型、换模型或丢附件。
- `WB_DOWNLOAD_FAILED` / `WB_RESULT_INVALID`：若附 `generationStatus=succeeded`，生成已完成；保存 `taskId`、已有 ZIP，使用 `--resume` 恢复，禁止重新生成。异常 ZIP 不执行其中的脚本或程序。
- `WB_REQUEST_PARAMETER_MISMATCH`：后端实际参数与本地显式请求不一致，必须说明差异；参数比对以显式请求为准，不能用后端返回值覆盖用户要求；该告警不代表检测了成品文件。
- `WB_TASK_ALREADY_TERMINAL`：展示既有终态，不自动再次生成。
- `WB_TASK_IN_PROGRESS`：同一 SeaWork 会话已有本地生成进程；等待原任务完成或按其 taskId 查询，不并发修改活跃会话。
- `WB_BALANCE_INSUFFICIENT`：必须完整回复“清绘平台余额不足，请立即充值。https://qhuiai.com/home?openType=recharge”，链接紧跟句子且可点击。以脚本 `errorMessage` 和 `action.url` 为准，不遗漏链接、不自动打开充值页、不重试付费生成。 链接文字必须为完整 URL，不替换成站点名称、“点击充值”或链接卡片。
- `WB_CANCEL_FAILED`：任务状态恢复为 generating，继续查询原任务，不伪造取消成功。
- 取消接口返回成功：表示远端任务已停止，不代表清风账单必然退款；不得根据清绘本地是否有成功账单行推断退款，应以清风实际账单为准。
- `WB_WATERMARK_AGREEMENT_REQUIRED`：目标服务仍有旧下载拦截，报告成品已生成、下载未完成及 backendUpdateRequired；保留原 taskId，待服务更新后恢复。不给出确认页操作、不调用确认接口，不重新付费生成。

## 2.0.0 授权监控与交付扩展

- `WB_AUTH_REQUEST_CHANGED`：旧监控跟踪的请求已改变，停止旧监控，不领取另一请求继续旧任务。
- `awaiting_authorization + waitTimedOut=true`：仅本次窗口结束，在原有效期内接续同一 requestId，不重新申请。
- `WB_NETWORK_UNAVAILABLE`：生成、恢复等业务网络异常，保留原任务；不当作登录失效。授权封装仍可返回既有 `WB_DEVICE_NETWORK_ERROR`。
- `WB_MEMBERSHIP_UNAVAILABLE`：会员查询失败，不按非会员降级，不伪造去水印或重新生成。
- `WB_LAST_FRAME_UNAVAILABLE` / `lastFrameError`：主视频成功仍正常交付；只能恢复已归档尾帧，不能自行抽帧或再次生成。
- `WB_RESULT_ARTIFACTS_INVALID` / `WB_RESULT_ARTIFACT_UNAVAILABLE` / `artifactErrors`：独立说明清单或附属资源失败，保留成功主成品，按原任务恢复。
- `WB_RESULT_METADATA_INVALID` / `metadataError`：公开元数据不可用，不推翻已成功的主成品。


## 共享授权与运行环境

- `WB_AUTH_CHANGED`：共享清绘账号已退出或切换，停止旧任务的自动操作，不自动换号或重新付费生成。
- `WB_AUTH_INSTALLATION_CHANGED`：命令所属 Skill 已卸载或重装，停止旧进程，使用新安装的包，不恢复旧安装实例。
- `WB_AUTH_STATE_INVALID`：私有副本或公共索引格式、环境或修订不一致。明确报错，不打印凭证，不静默选用旧 Refresh Token。
- 私有文件权限或同步写入失败必须作为错误处理；修复权限后查询原授权，无当前有效副本时重新授权，不能假报已经同步。
- 全部参与包卸载后重装返回 login_required 是预期行为，残留索引、共享 Python 和成品不能恢复登录。
- `.venv` 不在 Skill 目录是正常状态，使用原 bootstrap.py/run.sh 检查共享缓存，不由模型另建环境或安装全局依赖。
