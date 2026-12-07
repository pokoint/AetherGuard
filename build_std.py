#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_std.py — 一键使用本地 Gradle 8.7 + AGP 8.4.2 + Chaquopy 17.2.0 构建带内嵌 Python + AetherSwap 的签名 APK。
产物输出到当前目录 SteamToken.apk，并自动执行 apksigner / zipalign / aapt2 校验。
"""
import glob
import os
import platform
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.join(ROOT, "android-project")
SDK = os.path.join(ROOT, "build-env", "sdk")
GRADLE_BIN = os.path.join(ROOT, "build-env", "gradle-8.7", "bin",
                          "gradle.bat" if platform.system() == "Windows" else "gradle")
BT = os.path.join(SDK, "build-tools", "34.0.0")
EXE = ".exe" if platform.system() == "Windows" else ""
AAPT2 = os.path.join(BT, "aapt2" + EXE)
ZIPALIGN = os.path.join(BT, "zipalign" + EXE)
APKSIGNER = os.path.join(BT, "lib", "apksigner.jar")


def find_jdk_home():
    cands = (
        glob.glob(os.path.join(ROOT, "build-env", "jdk-17*", "Contents", "Home"))
        + glob.glob(os.path.join(ROOT, "build-env", "jdk-17*", "*", "Contents", "Home"))
        + glob.glob(os.path.join(ROOT, "build-env", "jdk-17*"))
    )
    for d in cands:
        if os.path.isfile(os.path.join(d, "bin", "javac" + EXE)):
            return d
    return os.environ.get("JAVA_HOME", "")


def run(cmd, desc, env=None, check=True):
    print(f"\n>>> [{desc}]\n    {' '.join(str(c) for c in cmd)}")
    r = subprocess.run(cmd, env=env, text=True, timeout=1800)
    if r.returncode != 0 and check:
        sys.exit(f"[FATAL] {desc} 失败，exit={r.returncode}")
    return r


def main():
    jdk_home = find_jdk_home()
    if not jdk_home or not os.path.exists(GRADLE_BIN):
        sys.exit(f"[FATAL] 缺少 JDK 或 Gradle: jdk={jdk_home}, gradle={GRADLE_BIN}")

    env = os.environ.copy()
    env["JAVA_HOME"] = jdk_home
    env["ANDROID_HOME"] = SDK
    env["ANDROID_SDK_ROOT"] = SDK
    env["PATH"] = os.path.join(jdk_home, "bin") + os.pathsep + env.get("PATH", "")
    local_py312 = os.path.join(os.path.expanduser("~"), ".local", "bin", "python3.12")
    if not env.get("CHAQUOPY_BUILD_PYTHON") and os.path.isfile(local_py312):
        env["CHAQUOPY_BUILD_PYTHON"] = local_py312

    # Clean __pycache__ before bundling into Chaquopy assets
    py_root = os.path.join(PROJ, "app", "src", "main", "python")
    for cur_dir, dirs, _ in os.walk(py_root):
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(cur_dir, "__pycache__"), ignore_errors=True)
            dirs.remove("__pycache__")

    run([GRADLE_BIN, "--no-daemon", "-p", PROJ, "assembleRelease"], "Gradle assembleRelease", env=env)

    built_apk = os.path.join(PROJ, "app", "build", "outputs", "apk", "release", "app-release.apk")
    if not os.path.isfile(built_apk):
        sys.exit(f"[FATAL] 未找到构建产物: {built_apk}")

    final = os.path.join(ROOT, "AetherGuard.apk")
    shutil.copy2(built_apk, final)

    java_bin = os.path.join(jdk_home, "bin", "java" + EXE)
    run([ZIPALIGN, "-c", "-v", "4", final], "zipalign verify", env=env)
    r = run([java_bin, "-jar", APKSIGNER, "verify", "--verbose", "--print-certs",
             "--min-sdk-version", "24", "--max-sdk-version", "34", final],
            "apksigner verify", env=env, check=False)
    run([AAPT2, "dump", "badging", final], "aapt2 badging", env=env, check=False)

    print("\n" + "=" * 60)
    print(f"  BUILD SUCCESS -> {final} ({os.path.getsize(final)} bytes)")
    print("=" * 60)
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
