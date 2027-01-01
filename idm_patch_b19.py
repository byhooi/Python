#!/usr/bin/env python3
r"""IDM 6.43

用法：
    python idm_patch.py                      # 自动定位 IDM + 默认名 YG
    python idm_patch.py --dir PATH           # 安装目录或 IDMan.exe 路径
    python idm_patch.py --name YG            # 激活名字
    python idm_patch.py --email a@b.com      # Email
    python idm_patch.py --serial XXXXX-XXXXX-XXXXX-XXXXX
    python idm_patch.py --restore            # 还原原版 + 清注册信息
    python idm_patch.py --rebuild            # 由 .bak 还原后重打全部补丁
    python idm_patch.py --dry-run            # 只检查不写
"""

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import time

# Windows 控制台默认走 locale(cp936)，中文会乱码；统一成 utf-8 输出。
if os.name == "nt":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = 0x400C00  # 文件偏移 = VA - BASE

# 系统工具目录：Windows 用 %SystemRoot%，WSL 下退回 /mnt/c。
SYS32 = (
    os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    if os.name == "nt"
    else "/mnt/c/Windows/System32"
)


def off(va):
    return va - BASE


def build_id(path):
    """(大小, PE TimeDateStamp) 作为构建指纹。

    同版本号的两次编译（如 6.43.15.2 / 6.43.15.3）字节不同但大小可能一致，
    只比大小会把旧构建的 .bak 误判为可还原基准。
    """
    try:
        with open(path, "rb") as f:
            e = struct.unpack_from("<I", f.read(0x40), 0x3C)[0]
            f.seek(e + 8)
            return (os.path.getsize(path), struct.unpack("<I", f.read(4))[0])
    except (OSError, struct.error):
        return (os.path.getsize(path) if os.path.exists(path) else -1, -1)


FUNC_VA = 0x450CF0
FLAG_VA = 0x7F7D24
ORIG_A = bytes.fromhex("558dac24dcfbffff81ec240400006a")
DISP = (FLAG_VA - (FUNC_VA + 5)) & 0xFFFFFFFF
STUB_A = b"\xe8\x00\x00\x00\x00\x59\x31\xc0\x89\x81" + struct.pack("<I", DISP) + b"\xc3"
GUARD_VA = 0x449BA0
ORIG_B = bytes.fromhex("c68424260200")
STUB_B = bytes.fromhex("b801000000c3")
ORIG_C = bytes.fromhex("e84c05feff83c410")
STUB_C = bytes.fromhex("5959595931c09090")
ORIG_C2 = bytes.fromhex("e85c02feff83c410")
NETCHK_VA = 0x520BE0
ORIG_D = bytes.fromhex("6aff68b919")
STUB_D = bytes.fromhex("31c0c20c00")
ORIG_E = bytes.fromhex("ff1534168000")
STUB_E = b"\x90" * 6
PROTCHK_VA = 0x46CFE0
ORIG_F = bytes.fromhex("558dac2450fc")
STUB_F = bytes.fromhex("31c0c3")


ENVCHK1_VA = 0x45EE90
ORIG_G = bytes.fromhex("6aff6838546d")
STUB_G = bytes.fromhex("31c0c3909090")
ENVCHK2_VA = 0x458BF0
ORIG_H = bytes.fromhex("558dac24f4fd")
STUB_H = bytes.fromhex("31c0c3909090")
NAG36_VA = 0x486F96
ORIG_I = bytes.fromhex("e895dffeff")
STUB_I = bytes.fromhex("9090909090")


TRIALCHK_VA = 0x466F20
ORIG_J = bytes.fromhex("558dac24fcfe")
STUB_J = bytes.fromhex("31c0c3909090")

TRIAL30_VA = 0x4535B9
ORIG_K = bytes.fromhex("e872190200")
STUB_K = b"\x90" * 5
NAGDAYS_VA = 0x48FEC9
ORIG_L = bytes.fromhex("e86250feff")
STUB_L = bytes.fromhex("31c0909090")
NAGEXP_VA = 0x494A60
ORIG_M = bytes.fromhex("e8cb04feff")
STUB_M = b"\x90" * 5
NEWTRIAL_VA = 0x47D3D0
ORIG_N = bytes.fromhex("a1c46d800068")
STUB_N = bytes.fromhex("b801000000c3")
ENDTRIAL_VA = 0x46E3D0
ORIG_O = bytes.fromhex("558bec6aff68")
STUB_O = bytes.fromhex("b801000000c3")
TRIAL30B_VA = 0x4762C0
ORIG_P = bytes.fromhex("6aff6818326d")
STUB_P = bytes.fromhex("31c0c3909090")
B1_VA, B1_ORIG, B1_STUB = (
    0x4759ED,
    bytes.fromhex("0f858d080000"),
    bytes.fromhex("e98e08000090"),
)
B2_VA, B2_ORIG, B2_STUB = (
    0x47C79D,
    bytes.fromhex("0f85b8080000"),
    bytes.fromhex("e9b908000090"),
)
B3_VA, B3_ORIG, B3_STUB = (
    0x492459,
    bytes.fromhex("0f85a7d3ffff"),
    bytes.fromhex("e9a8d3ffff90"),
)
B4_VA, B4_ORIG, B4_STUB = (
    0x494275,
    bytes.fromhex("0f858bb5ffff"),
    bytes.fromhex("e98cb5ffff90"),
)
B5_VA, B5_ORIG, B5_STUB = (
    0x494A89,
    bytes.fromhex("0f8577adffff"),
    bytes.fromhex("e978adffff90"),
)

CORRUPT_DLG_VA = 0x484E40
ORIG_Q = bytes.fromhex("558bec83e4f8")
STUB_Q = bytes.fromhex("31c0c3909090")
CORRUPT_FLAG_VA = 0x49A340
ORIG_R = bytes.fromhex("b801000000")
STUB_R = bytes.fromhex("31c0909090")

UPD_GATE_VA = 0x45A630
ORIG_S = bytes.fromhex("83ec44a178fe7f00")
STUB_S = bytes.fromhex("b801000000c3")

UPD_CHK_VA = 0x4BAEC0
ORIG_T = bytes.fromhex("558bec6aff684d7c6d")
STUB_T = bytes.fromhex("31c0c3")

PATCHES = [
    ("A  0x450CF0", FUNC_VA, ORIG_A, STUB_A),
    ("C  0x4949DF", 0x4949DF, ORIG_C, STUB_C),
    ("C2 0x494CCF", 0x494CCF, ORIG_C2, STUB_C),
    ("D  0x520BE0", NETCHK_VA, ORIG_D, STUB_D),
    ("E1 0x49235D", 0x49235D, ORIG_E, STUB_E),
    ("E2 0x4928AB", 0x4928AB, ORIG_E, STUB_E),
    ("F  0x46CFE0", PROTCHK_VA, ORIG_F, STUB_F),
    ("G  0x45EE90", ENVCHK1_VA, ORIG_G, STUB_G),
    ("H  0x458BF0", ENVCHK2_VA, ORIG_H, STUB_H),
    ("I  0x486F96", NAG36_VA, ORIG_I, STUB_I),
    ("J  0x466F20", TRIALCHK_VA, ORIG_J, STUB_J),
    ("K  0x4535B9", TRIAL30_VA, ORIG_K, STUB_K),
    ("L  0x48FEC9", NAGDAYS_VA, ORIG_L, STUB_L),
    ("M  0x494A60", NAGEXP_VA, ORIG_M, STUB_M),
    ("N  0x47D3D0", NEWTRIAL_VA, ORIG_N, STUB_N),
    ("O  0x46E3D0", ENDTRIAL_VA, ORIG_O, STUB_O),
    ("P  0x4762C0", TRIAL30B_VA, ORIG_P, STUB_P),
    ("B1 0x4759ED", B1_VA, B1_ORIG, B1_STUB),
    ("B2 0x47C79D", B2_VA, B2_ORIG, B2_STUB),
    ("B3 0x492459", B3_VA, B3_ORIG, B3_STUB),
    ("B4 0x494275", B4_VA, B4_ORIG, B4_STUB),
    ("B5 0x494A89", B5_VA, B5_ORIG, B5_STUB),
    ("Q  0x484E40", CORRUPT_DLG_VA, ORIG_Q, STUB_Q),
    ("R  0x49A340", CORRUPT_FLAG_VA, ORIG_R, STUB_R),
    ("S  0x45A630", UPD_GATE_VA, ORIG_S, STUB_S),
    ("T  0x4BAEC0", UPD_CHK_VA, ORIG_T, STUB_T),
]


DEPRECATED = [
    ("B  0x449BA0", GUARD_VA, STUB_B, ORIG_B),
]

REG_KEY = r"Software\DownloadManager"
# 默认序列号（4 组各 5 位，0-based 索引 5/11/17 为 '-'）；仅显示用，--serial 可改。
SERIAL = "KFCV5-0KFCV-50KFC-V50KF"
MDATA_GUIDS = [
    "{79873CC5-3951-43ED-BDF9-D8759474B6FD}",
    "{E6871B76-C3C8-44DD-B947-ABFFE144860D}",
    "{84797876-C678-1780-A556-0CD06786780F}",
]
COMMON_DIRS = [
    r"C:\Program Files (x86)\Internet Download Manager",
    r"C:\Program Files\Internet Download Manager",
]


def _tool(*names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for n in names:
        if os.path.isabs(n) and os.path.exists(n):
            return n
    return None


REG = _tool("reg", "reg.exe", os.path.join(SYS32, "reg.exe"))
PWSH = _tool(
    "powershell",
    "powershell.exe",
    os.path.join(SYS32, r"WindowsPowerShell\v1.0\powershell.exe"),
)
TASKKILL = _tool("taskkill", "taskkill.exe", os.path.join(SYS32, "taskkill.exe"))


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    except OSError:
        return None


def _reg_get(hive, key, value):
    if os.name == "nt":
        try:
            import winreg

            h = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[
                hive
            ]
            with winreg.OpenKey(h, key) as k:
                return winreg.QueryValueEx(k, value)[0]
        except OSError:
            return None
    if not REG:
        return None
    r = _run([REG, "query", "%s\\%s" % (hive, key), "/v", value])
    if not r or r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0] == value:
            return parts[2].strip()
    return None


def _reg_set(value, data):
    if os.name == "nt":
        try:
            import winreg

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as k:
                winreg.SetValueEx(k, value, 0, winreg.REG_SZ, data)
            return True
        except OSError:
            return False
    if not REG:
        return False
    r = _run(
        [REG, "add", "HKCU\\" + REG_KEY, "/v", value, "/t", "REG_SZ", "/d", data, "/f"]
    )
    return bool(r and r.returncode == 0)


def _proc_path():
    if not PWSH:
        return None
    r = _run(
        [
            PWSH,
            "-NoProfile",
            "-Command",
            "(Get-Process IDMan -ErrorAction SilentlyContinue | "
            "Select-Object -First 1).Path",
        ]
    )
    if r and r.returncode == 0:
        return r.stdout.strip() or None
    return None


def _to_native(p):
    if not p or os.name == "nt" or p.startswith("/"):
        return p
    w = shutil.which("wslpath")
    if not w:
        return p
    r = _run([w, "-u", p])
    return r.stdout.strip() if r and r.returncode == 0 else p


def _exe_in(p):
    """目录 -> 里面的 idman.exe（大小写不敏感）；文件 -> 原样返回。"""
    if p and os.path.isdir(p):
        for n in os.listdir(p):
            if n.lower() == "idman.exe":
                return os.path.join(p, n)
        return os.path.join(p, "IDMan.exe")
    return p


def find_idm(path=None):
    if path:
        return _exe_in(_to_native(path.strip('"')))
    cands = []
    exe = _reg_get("HKCU", REG_KEY, "ExePath")
    if exe:
        cands.append(exe)
    loc = _reg_get(
        "HKLM",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
        r"\Internet Download Manager",
        "InstallLocation",
    )
    if loc:
        cands.append(os.path.join(loc, "IDMan.exe"))
    exe = _proc_path()
    if exe:
        cands.append(exe)
    cands += [os.path.join(d, "IDMan.exe") for d in COMMON_DIRS]
    cands.append(os.path.join(HERE, "IDMan.exe"))
    for c in cands:
        n = _to_native(c)
        if n and os.path.exists(n):
            return n
    return None


def stop_idm():
    if TASKKILL:
        _run([TASKKILL, "/F", "/IM", "IDMan.exe"])
        time.sleep(1)  # 等文件句柄释放，写入失败时下面还有重试兜底


def _is_admin():
    if os.name != "nt":
        return True
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def _try_elevate():
    """写 exe 被日时，用 UAC 以管理员在新窗口重跑本脚本（保留原参数）。"""
    if os.name != "nt" or _is_admin():
        return False
    import ctypes

    script = os.path.abspath(sys.argv[0])
    inner = subprocess.list2cmdline([sys.executable, script] + sys.argv[1:])
    try:
        # cmd 规则：首字符为引号时会剥掉首尾引号，故外层只包一对。
        rc = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            os.path.join(SYS32, "cmd.exe"),
            '/k "{}"'.format(inner),
            None,
            1,
        )
    except Exception:
        return False
    if rc > 32:
        print("[+] 已请求管理员权限，正在新窗口重跑（UAC 弹窗请点『是』）...")
        return True
    print("[!] 提权被拒绝（UAC）。请右键『以管理员身份运行』后重试。")
    return False


def clear_mdata():
    removed = []
    if os.name == "nt":
        try:
            import winreg
        except ImportError:
            return removed
        for guid in MDATA_GUIDS:
            for flags in (winreg.KEY_WOW64_32KEY, 0):
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        "Software\\Classes\\CLSID\\" + guid,
                        0,
                        winreg.KEY_SET_VALUE | flags,
                    ) as k:
                        winreg.DeleteValue(k, "MData")
                    removed.append(guid)
                    break
                except OSError:
                    continue
        return removed
    if not REG:
        return removed
    for guid in MDATA_GUIDS:
        r = _run(
            [
                REG,
                "delete",
                "HKCU\\Software\\Classes\\CLSID\\" + guid,
                "/v",
                "MData",
                "/f",
                "/reg:32",
            ]
        )
        if r and r.returncode == 0:
            removed.append(guid)
    return removed


def clear_reg_owner():
    """删除伪造/残留的注册信息，使 IDM 回到未激活(trial)状态。"""
    removed = []
    for v in ("FName", "LName", "Email", "Serial"):
        if os.name == "nt":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE
                ) as k:
                    winreg.DeleteValue(k, v)
                removed.append(v)
            except OSError:
                continue
        elif REG:
            r = _run([REG, "delete", "HKCU\\" + REG_KEY, "/v", v, "/f"])
            if r and r.returncode == 0:
                removed.append(v)
    return removed


def restore_file(exe):
    """从 exe.bak 还原原版文件。"""
    bak = exe + ".bak"
    if not os.path.exists(bak):
        print("[!] 没有备份 %s，无法还原" % bak)
        return "no-bak"
    # 跨构建防护：.bak 与当前 exe 非同一构建 = 升级后遗留的旧版备份，
    # 直接还原会把 exe 覆盖成旧构建（本脚本曾因此把 build11 打回 build10）。
    if build_id(bak) != build_id(exe):
        print(
            "[!] 拒绝还原：%s(%d) 与当前 exe(%d) 不是同一构建。"
            % (bak, os.path.getsize(bak), os.path.getsize(exe))
        )
        print("    旧 .bak 若强还原会跨版本覆盖；如确要重打，请先用新版原版覆盖 .bak。")
        return "stale"
    for attempt in range(10):
        try:
            shutil.copy2(bak, exe)
            break
        except PermissionError:
            if attempt == 9:
                print("[!] 无法写入 %s（被占用或无权限）。" % exe)
                print("    请彻底退出 IDM（含托盘），或右键以管理员身份重跑。")
                return "locked"
            time.sleep(0.5)
    with open(exe, "rb") as f:
        md5 = hashlib.md5(f.read()).hexdigest()
    print("[+] 已从 %s 还原原版" % bak)
    print("[+] md5 %s" % md5)
    return "restored"


def patch_file(exe, write=True):
    bak = exe + ".bak"
    data = bytearray(open(exe, "rb").read())
    todo = []
    cleanup = []
    already = 0
    # 先清理废弃补丁残留（旧 B stub），再做常规补丁检查
    for label, va, stub, orig in DEPRECATED:
        o = off(va)
        if bytes(data[o : o + len(stub)]) == stub:
            print("[!] 检测到废弃补丁残留：%s（会导致下载崩溃，自动还原）" % label)
            cleanup.append((o, orig, label))
    for label, va, orig, new in PATCHES:
        o = off(va)
        cur = bytes(data[o : o + len(new)])
        if cur == new:
            print("[=] %-38s already patched" % label)
            already += 1
            continue
        if bytes(data[o : o + len(orig)]) != orig:
            print(
                "[!] unsupported at %#x (%s): %s"
                % (o, label, bytes(data[o : o + 16]).hex())
            )
            print("    re-analyze and update PATCHES in this script.")
            return "unsupported"
        todo.append((o, new, label))
    if not todo and not cleanup:
        return "patched"
    if not write:
        for o, orig, label in cleanup:
            print("[~] %-38s would restore deprecated stub" % label)
        for o, new, label in todo:
            print("[~] %-38s would patch file %#x" % (label, o))
        return "dry"
    if not os.path.exists(bak):
        shutil.copy2(exe, bak)
        print("[+] backup ->", bak)
    elif build_id(bak) != build_id(exe):
        # 旧构建遗留的 .bak；仅当 exe 尚未打过补丁时才用其刷新，避免把已补丁文件存成基准。
        if not already:
            shutil.copy2(exe, bak)
            print("[!] .bak 为旧构建遗留，已用当前原版刷新 ->", bak)
        else:
            print(
                "[!] .bak 与当前 exe 非同一构建，且 exe 已含补丁 → 未刷新 .bak（请手动确认）"
            )
    for o, orig, label in cleanup:
        data[o : o + len(orig)] = orig
        print("[+] %-38s 已清理（还原原版）" % label)
    for o, new, label in todo:
        data[o : o + len(new)] = new
        print("[+] %-38s file %#x" % (label, o))
    for attempt in range(10):
        try:
            with open(exe, "wb") as f:
                f.write(data)
            break
        except PermissionError:
            if attempt == 9:
                print("[!] 无法写入 %s（被占用或无权限）。" % exe)
                print("    请彻底退出 IDM（含托盘），或右键以管理员身份重跑。")
                return "locked"
            time.sleep(0.5)
    print("[+] patch OK. md5 %s" % hashlib.md5(bytes(data)).hexdigest())
    return "ok"


def main():
    ap = argparse.ArgumentParser(
        description="IDM 6.43b19 disk patch + registration info"
    )
    ap.add_argument(
        "--dir",
        "--install-dir",
        dest="dir",
        metavar="PATH",
        help="IDM 安装目录或 IDMan.exe 路径（默认自动检测）",
    )
    ap.add_argument("--name", default="YG", help="激活名字 (default: YG)")
    ap.add_argument("--email", default=None, help="Email（默认 <name>@localhost）")
    ap.add_argument("--serial", default=None, help="自定义序列号（默认 %s）" % SERIAL)
    ap.add_argument(
        "--restore",
        action="store_true",
        help="还原原版 exe 并清除注册信息（回到未激活 trial）",
    )
    ap.add_argument(
        "--rebuild",
        action="store_true",
        help="由 .bak 还原后重打全部补丁（可复现 md5）",
    )
    ap.add_argument("--dry-run", action="store_true", help="check only")
    a = ap.parse_args()

    exe = find_idm(a.dir)
    if not exe or not os.path.exists(exe):
        print("[!] 未找到 IDMan.exe；请用 --exe 指定文件或 --dir 指定安装目录")
        return 2
    print("[*] target:", exe)

    if a.restore:
        if a.dry_run:
            print("[~] would restore from %s" % (exe + ".bak"))
            print("[~] would clear FName/LName/Email/Serial (回到未激活)")
            return 0
        stop_idm()
        st = restore_file(exe)
        if st == "locked":
            return 0 if _try_elevate() else 1
        if st != "restored":
            return 1
        rem = clear_reg_owner()
        print("[+] 已清除注册信息: %s" % (", ".join(rem) if rem else "(本就为空)"))
        print("[+] 当前状态: 未激活 (trial)")
        return 0

    if a.rebuild:
        if a.dry_run:
            print("[~] would restore %s then re-apply all patches" % (exe + ".bak"))
            return 0
        stop_idm()
        st = restore_file(exe)
        if st == "locked":
            return 0 if _try_elevate() else 1
        if st != "restored":
            return 1

    if not a.dry_run:
        stop_idm()

    state = patch_file(exe, write=not a.dry_run)
    if state == "locked":
        return 0 if _try_elevate() else 1
    if state == "unsupported":
        return 1

    if a.dry_run:
        print("[*] dry-run: no write")
        return 0

    ok = _reg_set("FName", a.name) and _reg_set("LName", a.name)
    email = a.email or (a.name + "@localhost")
    ok = _reg_set("Email", email) and ok
    print("[+] owner -> %s <%s>" % (a.name, email)) if ok else print(
        "[!] failed to write owner name"
    )

    serial = a.serial or SERIAL
    print("[+] serial -> %s" % serial) if _reg_set("Serial", serial) else print(
        "[!] failed to write serial"
    )

    rem = clear_mdata()
    print("[+] MData cleared: %s" % (", ".join(rem) if rem else "(none present)"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[!] 已中断")
        sys.exit(130)
