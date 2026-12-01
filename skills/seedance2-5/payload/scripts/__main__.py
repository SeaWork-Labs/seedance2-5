from __future__ import annotations

import argparse
import json
import sys
import time

import httpx
from pathlib import Path

from . import auth
from .auth_commands import execute
from .locks import ThreadOperationBusyError
from .client import ApiError, QinghuiClient
from .conversations import create_conversation, list_conversations, switch_conversation
from .credentials import CredentialError, Credentials
from .repository import Repository
from .settings import Settings
from .workflow import cancel, generate, require_thread_id, resume


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="清绘 Seedance-2.5 视频模型 WorkBuddy Skill")
    parser.add_argument("--login", action="store_true")
    parser.add_argument("--logout", action="store_true")
    parser.add_argument("--auth-status", action="store_true", help="校验已有 Skill 授权，必要时沿用现有刷新逻辑")
    parser.add_argument("--login-start", action="store_true", help="--login 的兼容别名；立即返回，不等待本机回调")
    parser.add_argument("--login-retry", action="store_true", help="仅在用户明确重试后重新申请失败、拒绝、取消或过期的设备授权")
    parser.add_argument("--login-status", action="store_true", help="按间隔查询并私有领取原授权，单次最多查询一次")
    parser.add_argument("--login-wait", action="store_true", help="有界监控并领取同一次设备授权")
    parser.add_argument("--login-wait-seconds", type=int, help="本次监控窗口为 1～600 秒，不延长设备码有效期")
    parser.add_argument("--login-request-id", default="", help="固定同一次非凭证授权标识")
    parser.add_argument("--login-open", action="store_true", help="重新展示原授权链接，不打开浏览器")
    parser.add_argument("--login-cancel", action="store_true", help="取消等待，不撤销已有 Skill 凭证")
    parser.add_argument("--capabilities", action="store_true")
    parser.add_argument("--list-conversations", action="store_true")
    parser.add_argument("--new-conversation", nargs="?", const="", metavar="ALIAS")
    parser.add_argument("--switch-conversation", metavar="MAPPING_ID")
    parser.add_argument("--resume", metavar="TASK_ID")
    parser.add_argument("--cancel", metavar="TASK_ID")
    parser.add_argument("--type", choices=["image", "video", "audio", "text"])
    parser.add_argument("--prompt", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--size", help="用户明确指定的画幅，例如 9:16；未指定时省略")
    parser.add_argument("--duration", type=int, help="用户明确指定的生成秒数；未指定时省略")
    parser.add_argument("--attachment", action="append", default=[])
    parser.add_argument("--parameters-json", default="{}")
    parser.add_argument("--thread-id", default="")
    parser.add_argument("--work-dir", type=Path, default=Path.cwd())
    return parser


def generation_parameters(args: argparse.Namespace) -> dict:
    parameters = json.loads(args.parameters_json)
    if not isinstance(parameters, dict):
        raise ApiError("WB_INVALID_PARAMETER", "parameters-json 必须是 JSON 对象")
    for field, value in (("size", args.size), ("time", args.duration)):
        if value is None:
            continue
        if field in parameters and str(parameters[field]) != str(value):
            raise ApiError("WB_INVALID_PARAMETER", f"{field} 的显式参数与 parameters-json 冲突，请先核对用户要求")
        parameters[field] = value
    return parameters


def main() -> int:
    args = _parser().parse_args()
    settings = Settings.load()
    credentials = Credentials()
    output_dir = args.work_dir.resolve() / settings.output_dir_name
    auth_command = any((args.login, args.auth_status, args.login_start, args.login_status,
                        args.login_wait, args.login_wait_seconds is not None, args.login_request_id,
                        args.login_open, args.login_cancel, args.logout))
    repository = None
    if not auth_command:
        output_dir.mkdir(parents=True, exist_ok=True)
        repository = Repository(output_dir / ".qinghui-workbuddy.sqlite3")
    client = QinghuiClient(settings, credentials)
    try:
        if args.login_retry and not (args.login or args.login_start):
            raise ValueError("--login-retry 必须与 --login 一起使用")
        if (args.login_wait_seconds is not None or args.login_request_id) and not args.login_wait:
            raise ValueError("监控时长和标识必须与 --login-wait 一起使用")
        if args.login_wait and any((args.login, args.login_start, args.login_status, args.login_open,
                                    args.login_cancel, args.logout, args.auth_status, args.capabilities,
                                    args.type, args.resume, args.cancel, args.list_conversations,
                                    args.new_conversation is not None, args.switch_conversation)):
            raise ValueError("--login-wait 是独立授权监控命令，不能与生成或其他操作混用")
        if args.auth_status:
            result = execute("auth-status")
        elif args.login or args.login_start:
            result = execute("login", retry=args.login_retry)
        elif args.login_status:
            result = execute("login-status")
        elif args.login_wait:
            result = execute("login-wait",
                             timeout_seconds=args.login_wait_seconds if args.login_wait_seconds is not None else 600,
                             request_id=args.login_request_id)
        elif args.login_open:
            result = execute("login-open")
        elif args.login_cancel:
            result = execute("login-cancel")
        elif args.logout:
            result = execute("logout")
        elif args.capabilities:
            result = {"status": "completed", "data": client.capabilities()}
        elif args.resume:
            result = resume(client, repository, args.resume, output_dir)
        elif args.cancel:
            result = {"status": "completed", "data": cancel(client, repository, args.cancel)}
        elif args.list_conversations:
            result = {
                "status": "completed",
                "data": list_conversations(client, require_thread_id(args.thread_id)),
            }
        elif args.new_conversation is not None:
            result = {
                "status": "completed",
                "data": create_conversation(
                    client, require_thread_id(args.thread_id), args.new_conversation
                ),
            }
        elif args.switch_conversation:
            result = {
                "status": "completed",
                "data": switch_conversation(
                    client,
                    require_thread_id(args.thread_id),
                    args.switch_conversation,
                ),
            }
        elif args.type:
            parameters = generation_parameters(args)
            thread_id = require_thread_id(args.thread_id)
            # 同一次生成命令先验证/刷新凭证，省去宿主单独检查后的第二轮命令调度。
            # 尚需登录时只返回 login_required；不上传附件、不创建付费任务或申请新设备码。
            auth_started = time.perf_counter()
            result = auth.authorization_status(client)
            auth_seconds = round(time.perf_counter() - auth_started, 4)
            print(json.dumps({
                "stage": "authorization_checked", "status": result["status"], "seconds": auth_seconds,
            }, ensure_ascii=False), file=sys.stderr, flush=True)
            if result["status"] == "authorized":
                result = generate(
                    client,
                    repository,
                    thread_id=thread_id,
                    generation_type=args.type,
                    prompt=args.prompt,
                    model=args.model,
                    attachments=args.attachment,
                    parameters=parameters,
                    output_dir=output_dir,
                )
            # 保留 localTotalSeconds 的原生成流程口径，授权检查耗时单列，避免混淆对照。
            result.setdefault("timings", {})["authCheckSeconds"] = auth_seconds
        else:
            raise ValueError("请指定 --login、会话操作、--type、--resume 或 --cancel")
    except (ApiError, auth.AuthError, CredentialError) as exc:
        result = {
            "status": "failed",
            "errorCode": getattr(exc, "code", "WB_LOGIN_FAILED"),
            "errorMessage": str(exc),
        }
        if isinstance(exc, ApiError) and exc.code in {"WB_AUTH_REQUIRED", "WB_AUTH_EXPIRED", "WB_AUTH_REVOKED"}:
            result["action"] = {"type": "login", "command": "--login"}
        if isinstance(exc, ApiError) and exc.code == "WB_BALANCE_INSUFFICIENT":
            recharge_url = settings.web_url("home?openType=recharge")
            result["errorMessage"] = "清绘平台余额不足，请立即充值。" + recharge_url
            result["action"] = {"type": "open_url", "url": recharge_url, "label": "立即充值"}
        if isinstance(exc, ApiError) and exc.code == "WB_WATERMARK_AGREEMENT_REQUIRED":
            # 新流程不再引导二次确认；旧服务拦截仍按下载失败报告，保留原任务。
            result["errorMessage"] = (
                "成品已生成，但当前清绘服务仍有旧版水印确认拦截，暂未完成下载。"
                "请联系维护人员更新服务后，用原 taskId 恢复下载；无需重新生成。"
            )
            result["backendUpdateRequired"] = True
        if isinstance(exc, ApiError):
            for key in ("taskId", "generationStatus", "archives"):
                if key in exc.data:
                    result[key] = exc.data[key]
    except ThreadOperationBusyError:
        auth._diagnostic("command_busy", error_code="WB_AUTH_BUSY")
        result = {"status": "failed", "errorCode": "WB_AUTH_BUSY", "errorMessage": "同一授权命令正在执行，请稍后查询原请求"}
    except KeyboardInterrupt:
        if args.login_wait:
            result = {"status": "interrupted", "message": "本次授权监控已停止，原授权未取消；未继续生成"}
        else:
            result = {"status": "cancelled", "message": "已请求取消；下次可按 taskId 恢复查询"}
    except httpx.HTTPError:
        result = {"status": "failed", "errorCode": "WB_NETWORK_UNAVAILABLE", "errorMessage": "清绘请求暂不可用，请保留原授权或任务稍后恢复"}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        result = {"status": "failed", "errorCode": "WB_INVALID_PARAMETER", "errorMessage": "输入参数或本地文件无效"}
    finally:
        client.close()
        if repository is not None:
            repository.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in {"completed", "authorized", "login_required", "awaiting_authorization", "canceled", "denied", "expired", "logged_out"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
