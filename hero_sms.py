#!/usr/bin/env python3
"""HeroSMS 历史号码可用性监测；单次运行，适合 WorkBuddy 定时任务。"""
import argparse
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

BASE = "https://hero-sms.com/api/v1"
HERE = Path(__file__).resolve().parent
DURATIONS = {24, 72, 168, 336, 720, 1440, 2160, 4320}
NETWORK_PROXY = "direct"
HISTORY_PAGE_SIZE = 25  # 官方 /activations/history 的 size 最大值为 25。


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def lock(path):
    # 崩溃遗留锁不自动删除：避免另一个进程还在执行付费请求。
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Failure("LOCKED", "另一个任务正在运行，或上次异常退出留下锁文件；确认无任务运行后再删除 .lock 文件。")
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        path.unlink(missing_ok=True)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Failure("REDIRECT_BLOCKED", "接口发生重定向，已阻止携带密钥跳转，请核对官方 API 地址。")


def proxy_handler(mode):
    if mode == "direct":
        # 显式禁用 urllib 自动读取的环境变量与 Windows 系统代理。
        return ProxyHandler({})
    if mode == "system":
        return ProxyHandler()
    if isinstance(mode, str):
        try:
            parsed = urlsplit(mode)
            valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.port
                     and not parsed.username and not parsed.password
                     and parsed.path in ("", "/") and not parsed.query and not parsed.fragment)
        except ValueError:
            valid = False
        if valid:
            return ProxyHandler({"http": mode, "https": mode})
    raise Failure("CONFIG_ERROR", "proxy 必须为 direct、system 或不含账号密码的 HTTP 代理地址（含端口）。")


def api(key, path, body=None, query=None):
    url = BASE + path + ("?" + urlencode(query) if query else "")
    req = Request(url, data=json.dumps(body).encode() if body is not None else None,
                  headers={"Authorization": "ApiKey " + key, "Accept": "application/json",
                           "Content-Type": "application/json"},
                  method="POST" if body is not None else "GET")
    try:
        with build_opener(proxy_handler(NETWORK_PROXY), NoRedirect()).open(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as e:
        try:
            error = json.loads(e.read().decode("utf-8"))
        except (ValueError, UnicodeError):
            error = {}
        code = error.get("title") or "HTTP_" + str(e.code)
        # 不输出完整请求、响应和密钥；不自动重试，包括付费 POST。
        messages = {
            "SIM_OFFLINE": "号码不再可用，接口无法强制恢复。",
            "SIM_TEMPORARY_OFFLINE": "号码暂时离线，等待下次定时检查。",
        }
        message = messages.get(code, "接口拒绝请求（HTTP %s，%s），请在官网核对。" % (e.code, code))
        if e.code == 422 and isinstance(error.get("errors"), dict):
            # 只显示文档中的参数校验错误，不输出原始响应或鉴权字段。
            allowed = {"from", "to", "search", "size", "page", "sort", "duration", "activationId"}
            hints = []
            for field, values in error["errors"].items():
                if field not in allowed:
                    continue
                values = values if isinstance(values, list) else [values]
                for value in values[:3]:
                    if isinstance(value, str):
                        safe = value.replace(key, "[已隐藏密钥]")
                        # 不显示可能含敏感查询参数的 URL 或响应中的鉴权片段。
                        if "://" in safe or "authorization" in safe.lower() or "api_key" in safe.lower():
                            safe = "该参数校验失败（含敏感内容已隐藏）"
                        hints.append("%s: %s" % (field, safe[:300]))
            if hints:
                message += " 参数错误：" + "；".join(hints)
        raise Failure(code, message) from None
    except (URLError, TimeoutError, OSError) as e:
        reason = e.reason if isinstance(e, URLError) else e
        # 只输出异常类型和数字错误码，不泄漏 URL、代理密码或 API 密钥。
        detail = type(reason).__name__
        number = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
        if isinstance(number, int):
            detail += "，错误码 %s" % number
        mode = "直连" if NETWORK_PROXY == "direct" else "代理"
        raise Failure("NETWORK_ERROR", "网络连接失败（%s；%s）。请检查网络/代理设置；不会自动重试付费请求。" % (mode, detail)) from None
    except (ValueError, UnicodeError):
        raise Failure("INVALID_RESPONSE", "接口返回的内容不是有效 JSON。") from None


def digits(value):
    return "".join(c for c in str(value) if c.isdigit())


def find_activation(key, config):
    day = date.fromisoformat(config["history_date"])
    tz = timezone(timedelta(hours=float(config.get("timezone_offset_hours", 8))))
    start = datetime.combine(day, datetime.min.time(), tz)
    iso = lambda t: t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    found = {}
    for page in range(1, 101):
        result = api(key, "/activations/history", query={
            "from": iso(start), "to": iso(start + timedelta(days=1)),
            # 官网号码常带 + 或空格，search 只允许字母、数字、横线、下划线。
            "search": digits(config["phone"]), "page": page, "size": HISTORY_PAGE_SIZE,
        })
        rows = result.get("data")
        if not isinstance(rows, list):
            raise Failure("INVALID_RESPONSE", "历史记录 data 格式与文档不符。")
        for row in rows:
            if digits(row.get("phone", "")) != digits(config["phone"]):
                continue
            if config.get("service") and row.get("service") != config["service"]:
                continue
            activation_id = row.get("id")
            if not isinstance(activation_id, int) or activation_id <= 0:
                raise Failure("INVALID_RESPONSE", "历史记录缺少有效激活 ID。")
            if config.get("activation_id") is not None and activation_id != config["activation_id"]:
                continue
            found[activation_id] = row
        more = result.get("meta", {}).get("hasMore")
        if more is False or (more is None and len(rows) < HISTORY_PAGE_SIZE):
            break
    else:
        raise Failure("TOO_MANY_PAGES", "历史记录超过 100 页，请直接配置 activation_id。")
    if not found:
        raise Failure("NOT_FOUND", "指定日期未找到该号码，请核对日期、时区或直接配置 activation_id。")
    if len(found) != 1:
        raise Failure("AMBIGUOUS", "同一号码有多条历史记录，候选激活 ID：%s；请在配置中指定 activation_id 或 service。" % ", ".join(map(str, found)))
    return next(iter(found))


def get_options(key, activation_id):
    result = api(key, "/activations/%s/reactivate/options" % activation_id)
    options = result.get("data", {}).get("options")
    if not isinstance(options, list):
        raise Failure("INVALID_RESPONSE", "可恢复选项格式与文档不符。")
    for option in options:
        duration = option.get("duration", {})
        try:
            price = Decimal(str(option["price"]))
            value = Decimal(str(duration["value"]))
            valid = price.is_finite() and price >= 0 and value.is_finite() and value > 0
        except (KeyError, InvalidOperation, TypeError):
            valid = False
        if not valid or duration.get("unit") not in ("hour", "minute"):
            raise Failure("INVALID_RESPONSE", "可恢复选项包含无效价格或时长。")
    return options


def perform(args, config, state, state_path, key):
    target = {k: config.get(k) for k in ("phone", "history_date", "service", "activation_id", "timezone_offset_hours")}
    if state.get("target") != target:
        if state.get("payment"):
            raise Failure("PAYMENT_GUARD", "状态中有付费记录，不能直接更换目标；请先在官网核对，再使用独立状态文件。")
        state.clear()
        state["target"] = target
    activation_id = config.get("activation_id") or state.get("activation_id")
    if activation_id is not None and (isinstance(activation_id, bool) or not isinstance(activation_id, int) or activation_id <= 0):
        raise Failure("CONFIG_ERROR", "activation_id 必须是正整数。")
    if not state.get("activation_verified"):
        verified_config = dict(config)
        verified_config["activation_id"] = activation_id
        activation_id = find_activation(key, verified_config)
        state["activation_verified"] = True
    state["activation_id"] = activation_id
    save_json(state_path, state)
    if state.get("payment"):
        raise Failure("PAYMENT_GUARD", "已有续期请求记录，禁止重复付费。请在官网核对结果；本任务不会自动再次续期。")
    options = get_options(key, activation_id)
    if not options:
        return {"status": "UNAVAILABLE", "message": "当前没有可恢复使用的选项。", "activation_id": activation_id}
    text = "；".join("%s %s：%s（账户币种）" % (o["duration"]["value"],
        "小时" if o["duration"]["unit"] == "hour" else "分钟", o["price"]) for o in options)
    result = {"status": "AVAILABLE", "activation_id": activation_id, "options": options,
              "message": "历史号码出现可恢复选项：" + text + "。仅查询到选项，尚未实际续期；最终是否可用以续期结果为准。"}
    if not args.reactivate:
        return result
    if not args.confirm_payment or args.duration not in DURATIONS or args.max_price is None:
        raise Failure("PAYMENT_CONFIRMATION_REQUIRED", "付费须同时指定 --confirm-payment、--duration（文档支持的小时数）和 --max-price。")
    try:
        limit = Decimal(args.max_price)
        if not limit.is_finite() or limit < 0:
            raise InvalidOperation
    except InvalidOperation:
        raise Failure("CONFIG_ERROR", "最高费用必须是非负有限数值。") from None
    chosen = [o for o in options if o["duration"]["unit"] == "hour" and Decimal(str(o["duration"]["value"])) == args.duration]
    if len(chosen) != 1:
        raise Failure("DURATION_UNAVAILABLE", "当前无唯一匹配的续期时长，不执行付费。")
    if Decimal(str(chosen[0]["price"])) > limit:
        raise Failure("PRICE_TOO_HIGH", "查询价格超过最高费用，不执行付费。")
    # 文档没有锁价参数：费用上限只核对查询报价，并非服务器硬性扣费上限。
    state["payment"] = {"status": "pending", "duration": args.duration,
                        "quoted_price": chosen[0]["price"], "at": datetime.now(timezone.utc).isoformat()}
    save_json(state_path, state)  # 先落盘；失败/超时也保留保护记录。
    response = api(key, "/activations/%s/reactivate" % activation_id, body={"duration": args.duration})
    rows = response.get("data")
    if not isinstance(rows, list) or len(rows) != 1 or digits(rows[0].get("phone", "")) != digits(config["phone"]):
        raise Failure("PAYMENT_RESULT_UNCERTAIN", "续期响应格式异常或号码不匹配，禁止重试，请在官网核对扣费和订单。")
    state["payment"]["status"] = "success"
    state["payment"]["activation_id"] = rows[0].get("id")
    save_json(state_path, state)
    return {"status": "REACTIVATED", "activation_id": rows[0].get("id"),
            "expired_at": rows[0].get("expiredAt"), "message": "接口已返回恢复使用成功，请在官网查看号码和接收验证码。"}


def main():
    global NETWORK_PROXY
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=HERE / "hero_sms_config.json")
    p.add_argument("--state", type=Path, default=HERE / "hero_sms_state.json")
    p.add_argument("--proxy", help="覆盖配置的网络模式：direct、system 或 http://127.0.0.1:端口；默认直连")
    p.add_argument("--reactivate", action="store_true", help="手动执行一次付费恢复；不要放入定时任务")
    p.add_argument("--confirm-payment", action="store_true", help="确认付费，并接受报价与实际扣费可能变化")
    p.add_argument("--duration", type=int, help="续期小时数")
    p.add_argument("--max-price", help="查询报价上限，单位为账户币种；不是服务器锁价")
    args = p.parse_args()
    state = {}
    try:
        args.state.parent.mkdir(parents=True, exist_ok=True)
        with lock(args.state.with_suffix(args.state.suffix + ".lock")):
            config = read_json(args.config)
            if not config:
                raise Failure("CONFIG_ERROR", "请复制 hero_sms_config.example.json 为 hero_sms_config.json 并填写。")
            NETWORK_PROXY = args.proxy if args.proxy is not None else config.get("proxy", "direct")
            proxy_handler(NETWORK_PROXY)  # 在发出请求前校验，不触发网络。
            key = os.environ.get("HERO_SMS_API_KEY") or config.get("api_key", "")
            if not isinstance(key, str) or not key.strip():
                raise Failure("CONFIG_ERROR", "请设置 HERO_SMS_API_KEY 环境变量或配置 api_key。")
            if not digits(config.get("phone", "")):
                raise Failure("CONFIG_ERROR", "请填写有效 phone。")
            state = read_json(args.state)
            try:
                result = perform(args, config, state, args.state, key.strip())
                exit_code = 0
            except Failure as e:
                result = {"status": e.code, "message": str(e)}
                if state.get("payment", {}).get("status") == "pending":
                    result["message"] += " 已保存待核对付费记录，请检查官网；禁止直接重复请求。"
                exit_code = 0 if e.code in ("SIM_OFFLINE", "SIM_TEMPORARY_OFFLINE", "PAYMENT_GUARD") else 1
            fingerprint = json.dumps(result, ensure_ascii=False, sort_keys=True)
            result["notify"] = fingerprint != state.get("last_result")
            state["last_result"] = fingerprint
            state["checked_at"] = datetime.now(timezone.utc).isoformat()
            save_json(args.state, state)
    except (Failure, ValueError, TypeError, KeyError, OSError) as e:
        result = {"status": getattr(e, "code", "LOCAL_ERROR"), "notify": True,
                  "message": str(e) if isinstance(e, Failure) else "本地配置、状态文件或写入异常，请检查文件格式和权限。"}
        exit_code = 1
    result["phone"] = locals().get("config", {}).get("phone")
    result["checked_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(result, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
