"""Optional Windows notifications, independent of the web console and PushPlus."""
from __future__ import annotations

import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Optional
from xml.etree import ElementTree as ET
from uuid import uuid4

from app.runtime_env import get_bind_host, get_local_url, get_port, get_runtime_profile
from app.config_schema import notification_duration_seconds

_desktop_window = None
_android_notifier = None
_last_auth_notify_ts = {}
_event_notify_lock = threading.Lock()
_event_notify_ts: dict[str, float] = {}


def set_android_notifier(fn) -> None:
    global _android_notifier
    _android_notifier = fn


def reset_notify_dedupe_cache() -> None:
    """Clear per-event cooldown cache (primarily for tests)."""
    with _event_notify_lock:
        _event_notify_ts.clear()
    _last_auth_notify_ts.clear()


def _send_pushplus_async(title: str, body: str) -> None:
    def _worker() -> None:
        try:
            from app.config_loader import load_app_config_validated
            from app.notify import send_pushplus
            cfg = load_app_config_validated() or {}
            token = str((cfg.get("notify") or {}).get("pushplus_token") or "").strip()
            if token:
                send_pushplus(token, title, body.replace("\n", "<br>"))
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def notify_event(
    title: str,
    body: str,
    *,
    url: str = "",
    dedupe_key: str = "",
    min_interval: float = 0.0,
    pushplus: bool = False,
) -> bool:
    """Dispatch a high-priority Android popup notification (and optional PushPlus)."""
    if dedupe_key and min_interval > 0:
        now = time.monotonic()
        with _event_notify_lock:
            last = _event_notify_ts.get(dedupe_key)
            if last is not None and (now - last) < float(min_interval):
                return False
            _event_notify_ts[dedupe_key] = now

    delivered = False
    if _android_notifier is not None:
        try:
            _android_notifier(str(title or ""), str(body or ""), str(url or ""))
            delivered = True
        except Exception:
            pass
    if pushplus:
        _send_pushplus_async(str(title or ""), str(body or ""))
    return delivered


def _format_item_preview(item_names: Optional[list[str]], count: int) -> str:
    cleaned = [str(n).strip() for n in (item_names or []) if str(n or "").strip()]
    if not cleaned:
        return f"{count} 件饰品"
    if len(cleaned) == 1 and count <= 1:
        return cleaned[0]
    head = "、".join(cleaned[:2])
    if count > 2 or len(cleaned) > 2:
        return f"{head} 等共 {max(count, len(cleaned))} 件"
    return f"{head}（共 {max(count, len(cleaned))} 件）"


def notify_task_finished(
    summary: str,
    *,
    is_error: bool = False,
    url: str = "aetherguard://console",
    dedupe_key: str = "",
) -> bool:
    title = "AetherSwap · 任务异常暂停" if is_error else "AetherSwap · 任务已完成"
    return notify_event(
        title,
        summary or ("任务因异常已暂停，请返回控制台查看详情" if is_error else "本轮任务已执行完成"),
        url=url,
        dedupe_key=dedupe_key,
        min_interval=30.0 if dedupe_key else 0.0,
        pushplus=True,
    )


def notify_trade_received(
    count: int,
    item_names: Optional[list[str]] = None,
    *,
    source: str = "auto",
) -> bool:
    n = max(1, int(count or 0))
    preview = _format_item_preview(item_names, n)
    title = "AetherSwap · 报价已自动确认收货" if source == "auto" else "AetherSwap · 收货状态已同步"
    body = f"已核对并收取 {preview}，请留意 7 天交易保护与自动上架状态"
    return notify_event(title, body, url="aetherguard://console", pushplus=True)


def notify_item_sold(count: int, item_names: Optional[list[str]] = None) -> bool:
    n = max(1, int(count or 0))
    preview = _format_item_preview(item_names, n)
    return notify_event(
        "AetherSwap · Steam 市场已售出",
        f"确认售出 {preview}，已更新收益统计并检查后续补挂",
        url="aetherguard://console",
        pushplus=True,
    )


def notify_steam_confirmations(
    confs: Optional[list[dict]] = None,
    *,
    auto_confirmed: int = 0,
    error: str = "",
) -> bool:
    if error:
        return notify_event(
            "AetherGuard · 令牌自动确认失败",
            f"{error}，请点击前往令牌确认页手动处理",
            url="aetherguard://confirm",
            dedupe_key="conf_auto_err",
            min_interval=120.0,
            pushplus=True,
        )
    if auto_confirmed > 0:
        return notify_event(
            "AetherGuard · 令牌已自动确认",
            f"已自动完成 {int(auto_confirmed)} 项 Steam 市场挂单确认",
            url="aetherguard://console",
        )
    items = list(confs or [])
    if not items:
        return False
    snippets = []
    for c in items[:2]:
        if isinstance(c, dict):
            txt = str(c.get("headline") or c.get("type_name") or "").strip()
            summ = c.get("summary")
            if not txt and isinstance(summ, list) and summ:
                txt = str(summ[0]).strip()
            if txt:
                snippets.append(txt)
    detail = "；".join(snippets)
    if len(items) > 2:
        detail = f"{detail} 等 {len(items)} 项" if detail else f"共 {len(items)} 项待确认"
    body = f"收到 {len(items)} 项 Steam 令牌待确认" + (f"（{detail}）" if detail else "") + "，点击前往处理"
    return notify_event(
        "AetherGuard · 收到新的 Steam 令牌确认",
        body,
        url="aetherguard://confirm",
        pushplus=True,
    )


def notify_protection_ended(item_names: Optional[list[str]] = None, *, dedupe_key: str = "") -> bool:
    names = [str(n).strip() for n in (item_names or []) if str(n or "").strip()]
    count = max(1, len(names))
    preview = _format_item_preview(names, count)
    return notify_event(
        "AetherSwap · 7 天保护期已结束",
        f"{preview} 的 Steam 7 天交易保护倒计时已结束，现在可以自由交易或上架出售",
        url="aetherguard://console",
        dedupe_key=dedupe_key,
        min_interval=3600.0 if dedupe_key else 0.0,
        pushplus=True,
    )


def notify_trade_reversed(item_name: str, reason: str = "", *, dedupe_key: str = "") -> bool:
    name = (item_name or "未知饰品").strip()
    why = (reason or "保护期内库存消失").strip()
    return notify_event(
        "⚠️ AetherSwap · 对方已撤销交易",
        f"{name} 疑似被对方撤回交易（{why}），系统已自动标记为撤回并移出成本统计",
        url="aetherguard://console",
        dedupe_key=dedupe_key,
        min_interval=3600.0 if dedupe_key else 0.0,
        pushplus=True,
    )


def notify_auth_expired(platform: str, message: str = "") -> None:
    """Rate-limited native notification when Steam or BUFF cookies expire."""
    key = (platform or "auth").lower()
    now = time.monotonic()
    if now - _last_auth_notify_ts.get(key, 0.0) < 90.0:
        return
    _last_auth_notify_ts[key] = now
    if _android_notifier is not None:
        try:
            label = "Steam" if key == "steam" else "BUFF"
            _android_notifier(
                f"AetherSwap · {label} 登录已失效",
                message or f"{label} Cookie 已过期，请点击返回控制台重新登录授权",
                "",
            )
        except Exception:
            pass
APP_ID = "AetherSwap.Desktop"
PAYMENT_DASHBOARD_SCRIPT = """(() => {
    if (typeof window.openPaymentDashboard === 'function') {
        void window.openPaymentDashboard();
    } else if (typeof tabSwitch === 'function') {
        void tabSwitch('auto');
    }
    return true;
})()"""


def _focus_desktop_window(window) -> None:
    """Transfer keyboard focus from the Windows notification host."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    handle = window.native.Handle.ToInt64()
    if user32.SetForegroundWindow(handle):
        return
    foreground_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    current_thread = kernel32.GetCurrentThreadId()
    attached = foreground_thread != current_thread and user32.AttachThreadInput(current_thread, foreground_thread, True)
    try:
        user32.BringWindowToTop(handle)
        user32.SetForegroundWindow(handle)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, foreground_thread, False)


def _create_windows_toaster():
    import winreg
    from windows_toasts import InteractableWindowsToaster

    # Windows requires a registered AUMID for a distinct name and activation.
    # HKCU registration needs no administrator privileges or Start menu shortcut.
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        rf"Software\Classes\AppUserModelId\{APP_ID}",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "AetherSwap")
    return InteractableWindowsToaster("AetherSwap", notifierAUMID=APP_ID)


def set_desktop_window(window) -> None:
    """Keep the current pywebview window available for notification activation."""
    global _desktop_window
    _desktop_window = window


def _open_payment_console(log_fn: Callable[[str, str], None] | None = None) -> None:
    window = _desktop_window
    if window is not None:
        try:
            window.restore()
            window.show()
        except Exception as exc:
            if log_fn:
                log_fn(f"[Buff]   → GUI 窗口恢复失败 ({type(exc).__name__})，请手动切回应用", "warn")
            return
        try:
            # Activation may be refused when another application has focus.
            # Bring the window forward without leaving it permanently on top.
            was_on_top = window.on_top
            window.on_top = True
            window.on_top = was_on_top
            _focus_desktop_window(window)
        except Exception as exc:
            if log_fn:
                log_fn(f"[Buff]   → GUI 前台激活失败 ({type(exc).__name__})，继续在原窗口打开仪表盘", "warn")
        try:
            window.evaluate_js(PAYMENT_DASHBOARD_SCRIPT)
        except Exception as exc:
            if log_fn:
                log_fn(f"[Buff]   → GUI 仪表盘跳转失败 ({type(exc).__name__})，请在程序中切换仪表盘", "warn")
        return
    profile = get_runtime_profile()
    if log_fn:
        log_fn("[Buff]   → 当前后台进程没有 GUI 窗口，使用浏览器打开仪表盘；如已打开 GUI，请完整退出旧后台后重新启动", "warn")
    webbrowser.open(get_local_url(get_bind_host(profile), get_port()) + "/#payment")


def _schedule_notification_expiry(tag: str, group: str, seconds: int) -> Callable[[], None]:
    def expire() -> None:
        # A Timer runs on a different thread: initialize its own COM apartment
        # and never use the original thread's notifier or event registrations.
        initialized = False
        history = None
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
            from winrt.windows.ui.notifications import ToastNotificationManager
            init_apartment(ApartmentType.MULTI_THREADED)
            initialized = True
            history = ToastNotificationManager.history
            history.remove_grouped_tag_with_id(tag, group, APP_ID)
        except Exception:
            pass
        finally:
            history = None
            if initialized:
                uninit_apartment()

    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    return timer.cancel


def _show_payment_toast(toaster, toast, qr_image: Path | None = None) -> Callable[[], None]:
    """Retain the native notification and event tokens until checkout ends.

    Windows-Toasts.show_toast discards its ToastNotification on return. Keep
    that object alive and avoid converting activation arguments we do not use.
    """
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification

    seconds = notification_duration_seconds(getattr(toast, "display_seconds", 30))
    root = ET.Element("toast", launch=toast.tag, scenario="reminder", duration="long")
    binding = ET.SubElement(ET.SubElement(root, "visual"), "binding", template="ToastGeneric")
    for line in toast.text_fields:
        ET.SubElement(binding, "text").text = line
    if qr_image is not None:
        # Inline images keep the entire square; hero images crop payment codes.
        ET.SubElement(binding, "image", src=qr_image.as_uri(),
                      alt="付款二维码", **{"hint-align": "center"})
    actions = ET.SubElement(root, "actions")
    ET.SubElement(actions, "action", content="关闭通知", arguments="dismiss", activationType="system")
    document = XmlDocument()
    document.load_xml(ET.tostring(root, encoding="unicode"))
    notification = ToastNotification(document)
    notification.tag = toast.tag
    notification.group = toast.group
    notification.expiration_time = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    tokens = []
    cancel_expiry = None

    def release() -> None:
        nonlocal notification
        if notification is None:
            return
        if cancel_expiry is not None:
            cancel_expiry()
        try:
            for remove, token in tokens:
                remove(token)
        finally:
            tokens.clear()  # Bound methods also retain the native object.
            notification = None

    try:
        tokens.append((notification.remove_activated, notification.add_activated(
            lambda _sender, _args: toast.on_activated(None))))
        tokens.append((notification.remove_failed, notification.add_failed(
            lambda _sender, args: toast.on_failed(args))))
        toaster.toastNotifier.show(notification)
        cancel_expiry = _schedule_notification_expiry(toast.tag, toast.group, seconds)
    except Exception:
        release()
        raise
    return release


def notify_payment_required(
    name: str,
    unit_price: float,
    num: int,
    pay_type: str,
    log_fn: Callable[[str, str], None] | None = None,
    *,
    pay_url: str = "",
    duration_seconds: int = 30,
    qr_record=None,
) -> Callable[[], None] | None:
    """Show once on payment entry; return cleanup for the same checkout thread.

    WinRT stays initialized until payment waiting ends. No Windows dependencies
    are imported on other platforms or in server mode.
    """
    if _android_notifier is not None:
        try:
            label = {"alipay": "支付宝", "wechat": "微信"}.get(pay_type, pay_type)
            _android_notifier(
                "AetherSwap · BUFF 等待支付",
                f"{name} × {num} · 合计 ¥{unit_price * num:.2f}（{label}）",
                pay_url or "",
            )
        except Exception:
            pass
        return None
    profile = get_runtime_profile()
    if profile.platform != "win32" or not profile.can_open_gui:
        return None

    initialized = False
    toaster = toast = None
    release_notification = None
    failure = None
    qr_directory = None
    qr_image = None
    active = threading.Event()
    try:
        from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
        from windows_toasts import Toast

        init_apartment(ApartmentType.MULTI_THREADED)
        initialized = True
        toaster = _create_windows_toaster()
        label = {"alipay": "支付宝", "wechat": "微信"}.get(pay_type, pay_type)
        toast = Toast()
        toast.tag = uuid4().hex[:16]  # A finished timer cannot remove a later order.
        toast.group = "buff"
        toast.display_seconds = notification_duration_seconds(duration_seconds)
        toast.text_fields = [
            "AetherSwap · BUFF 等待支付",
            f"{name} × {num}\n合计 ¥{unit_price * num:.2f} · {label}",
            "点击返回控制台完成付款",
        ]
        if pay_url:
            try:
                from app.payment_qr import prepare_payment_qr
                record = qr_record or prepare_payment_qr({"pay_url": pay_url, "pay_type": pay_type})
                if not record.ready.wait(25) or not record.image:
                    raise ValueError("cashier QR unavailable")

                qr_directory = TemporaryDirectory(prefix="aetherswap-payment-")
                qr_image = Path(qr_directory.name) / "payment.png"
                qr_image.write_bytes(record.image)
                toast.text_fields[2] = (
                    f"请用{label}扫描下方二维码，按页面提示确认付款；点击通知返回控制台"
                )
            except Exception as exc:
                qr_image = None
                if qr_directory is not None:
                    qr_directory.cleanup()
                    qr_directory = None
                if log_fn:
                    log_fn(f"[Buff]   → 通知二维码生成失败 ({type(exc).__name__})，继续发送文字提醒", "warn")

        def on_activated(_event) -> None:
            if active.is_set():
                try:
                    if log_fn:
                        log_fn("[Buff]   → 已点击待付款通知，打开仪表盘", "info")
                    _open_payment_console(log_fn=log_fn)
                except Exception:
                    if log_fn:
                        log_fn("[Buff]   → 无法打开付款控制台，请手动切回应用", "warn")

        def on_failed(_event) -> None:
            if log_fn:
                log_fn("[Buff]   → Windows 未能显示待付款通知，请查看控制台", "warn")

        toast.on_activated = on_activated
        toast.on_failed = on_failed
        active.set()
        release_notification = _show_payment_toast(toaster, toast, qr_image=qr_image)
    except Exception as exc:
        failure = type(exc).__name__

    # Drop both the exception traceback and WinRT objects before uninitializing
    # COM. Releasing a notifier after its apartment is gone can crash Python.
    if failure is not None:
        active.clear()
        toaster = toast = None
        if initialized:
            uninit_apartment()
        if qr_directory is not None:
            qr_directory.cleanup()
        if log_fn:
            log_fn(f"[Buff]   → 系统通知不可用 ({failure})，请查看页面待付款提示", "warn")
        return None

    if log_fn:
        log_fn("[Buff]   → 已提交 Windows 待付款通知", "info")

    def dismiss() -> None:
        nonlocal toaster, toast, release_notification, qr_directory
        if not active.is_set():
            return
        active.clear()
        try:
            toaster.remove_toast(toast)
        except Exception:
            pass
        finally:
            try:
                if release_notification is not None:
                    release_notification()
            finally:
                release_notification = toaster = toast = None
                try:
                    if qr_directory is not None:
                        qr_directory.cleanup()
                        qr_directory = None
                finally:
                    uninit_apartment()

    return dismiss
