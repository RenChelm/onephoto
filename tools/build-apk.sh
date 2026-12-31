#!/usr/bin/env sh
# Build the Android package.
#
# Three things this handles that a bare `buildozer android debug` does not.
#
# 1. python-for-android runs `python -m venv venv` over its build venv at the
#    start of every run, once for each architecture.  Every time after the
#    first re-seeds ensurepip's pip on top of whatever was left, and the two
#    releases are shaped differently: pip 25.3 ships `build_env.py` as a
#    module, pip 26.x ships `build_env/` as a package.  The leftover package
#    directory shadows the module, so pip imports half of one release and
#    half of the other and dies with
#        ImportError: cannot import name 'BuildDependencyInstallError'
#    Deleting the venv makes every build behave like a first build.
#
# 2. Belt and braces for the same problem: pinning pip to the version
#    ensurepip bundles turns p4a's `pip install -U pip` into a no-op, so the
#    two releases can never be mixed in the first place.  The pin only names
#    pip, so it leaves the project's own requirements alone.  The version
#    comes from the Python p4a compiles, which a first build doesn't have
#    yet, so if that build fails it is pinned and tried once more.
#
# 3. buildozer needs `cython` on PATH and VIRTUAL_ENV set.  Without the
#    variable it installs p4a's build dependencies with `pip install --user`,
#    which pip refuses inside a venv.  `uv run` provides both, so nothing has
#    to be activated.
#
# Usage:  tools/build-apk.sh                       -> debug APK into bin/
#         tools/build-apk.sh release               -> release build
#         tools/build-apk.sh debug deploy run logcat
set -e

cd "$(dirname "$0")/.."

if [ $# -eq 0 ]; then
    set -- debug
fi

clear_build_venv() {
    echo "==> clearing python-for-android's build venv"
    rm -rf .buildozer/android/platform/build-*/build/venv
}

# Fails when p4a hasn't compiled its Python yet, so there's no version to read.
pin_pip() {
    HOSTPYTHON=$(ls .buildozer/android/platform/build-*/build/other_builds/hostpython3/desktop/hostpython3/native-build/root/usr/local/bin/python 2>/dev/null | head -1)
    [ -n "$HOSTPYTHON" ] || return 1
    SEEDED_PIP=$("$HOSTPYTHON" -c 'import ensurepip; print(ensurepip.version())' 2>/dev/null || true)
    [ -n "$SEEDED_PIP" ] || return 1
    echo "pip==$SEEDED_PIP" > .buildozer/pip-constraint.txt
    PIP_CONSTRAINT="$(pwd)/.buildozer/pip-constraint.txt"
    export PIP_CONSTRAINT
    echo "==> pinning the build venv to pip $SEEDED_PIP"
}

clear_build_venv
if ! pin_pip; then
    echo "==> first build: buildozer android $*"
    if uv run buildozer android "$@"; then
        exit 0
    fi
    pin_pip || exit 1
    echo "==> the first build failed, trying once more now that pip can be pinned"
    clear_build_venv
fi

echo "==> buildozer android $*"
exec uv run buildozer android "$@"
