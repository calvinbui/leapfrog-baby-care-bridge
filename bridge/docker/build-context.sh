#!/bin/bash
# Assemble the LeapFrog build context from an Android rootfs, the unmodified
# SDK libraries and the C sources. See the README for build host requirements.
set -euo pipefail

cd "$(dirname "$0")"

REPO=$(cd ../..; pwd)
ROOTFS_TARBALL=${ROOTFS_TARBALL:-$HOME/bionic-rootfs.tar.gz}
ROOTFS_DIR=${ROOTFS_DIR:-$HOME/bionic-rootfs}
DEVICE_APK_LIBS=${DEVICE_APK_LIBS:-$REPO/device_apk_libs}

sdk_libs=(libTUTKGlobalAPIs.so libIOTCAPIs.so libAVAPIs.so libsodium.so)
for lib in "${sdk_libs[@]}"; do
    src="$DEVICE_APK_LIBS/$lib"
    if [[ ! -f "$src" || ! -r "$src" || ! -s "$src" ]]; then
        echo "[build-context] ERROR: required library missing, unreadable or empty: $src" >&2
        exit 1
    fi
done

# 1. Lay down the chroot tree from either a tarball or an existing directory
echo "[build-context] preparing rootfs/"
rm -rf rootfs
mkdir -p rootfs
if [ -f "$ROOTFS_TARBALL" ]; then
    echo "  using tarball: $ROOTFS_TARBALL"
    tar -C rootfs --strip-components=1 -xzf "$ROOTFS_TARBALL"
elif [ -d "$ROOTFS_DIR" ]; then
    echo "  using directory: $ROOTFS_DIR (skipping bind-mounted /proc /sys /dev)"
    # `tar` with --exclude is the cleanest way to skip bind-mounted dirs
    # without unmounting them. We then make empty mountpoints below.
    ( cd "$ROOTFS_DIR" && tar -cf - \
            --exclude='./proc/*' --exclude='./sys/*' --exclude='./dev/*' \
            . ) | tar -C rootfs -xf -
else
    echo "[build-context] ERROR: need either ROOTFS_TARBALL ($ROOTFS_TARBALL) or ROOTFS_DIR ($ROOTFS_DIR)" >&2
    exit 1
fi

# Always make sure /proc /sys /dev exist as empty dirs (mountpoints inside container)
mkdir -p rootfs/proc rootfs/sys rootfs/dev

# 2. Keep temporary files and old binaries out of the image.
echo "[build-context] refreshing /data/local/tmp/ contents"
if [[ -L rootfs/data || -L rootfs/data/local ]]; then
    echo "[build-context] ERROR: unexpected symlink in rootfs/data/local" >&2
    exit 1
fi
rm -rf rootfs/data/local/tmp
mkdir -p rootfs/data/local/tmp
for lib in "${sdk_libs[@]}"; do
    cp "$DEVICE_APK_LIBS/$lib" rootfs/data/local/tmp/
done
cp "$REPO/bridge/leapfrog_native.c" "$REPO/bridge/dnsfix.c" \
    "$REPO/bridge/leapfrog_control.py" "$REPO/bridge/leapfrog_onvif.py" "$REPO/bridge/leapfrog_protocol.py" .

# Resolve Android linker symlinks relative to the chroot before image assembly.
echo "[build-context] resolving dangling symlinks under /system/"
for link in rootfs/system/bin/linker64 rootfs/system/bin/linker; do
    [ -L "$link" ] || continue
    target=$(readlink "$link")
    case "$target" in
        /*) src="rootfs$target" ;;
        *)  src="$(dirname "$link")/$target" ;;
    esac
    if [ -e "$src" ]; then
        echo "  $link -> $src (replacing symlink with concrete file)"
        rm -f "$link"
        cp "$src" "$link"
    else
        echo "  WARNING: $link points at $src but source is missing"
    fi
done
if [[ ! -f rootfs/system/bin/linker64 || ! -s rootfs/system/bin/linker64 || -L rootfs/system/bin/linker64 ]]; then
    echo "[build-context] ERROR: missing or unresolved /system/bin/linker64 in the Android rootfs" >&2
    exit 1
fi

# 3. Make sure /system/etc/resolv.conf exists (bionic resolver fallback)
mkdir -p rootfs/system/etc rootfs/etc
cat > rootfs/system/etc/resolv.conf << 'EOF'
nameserver 127.0.0.1
EOF
cp rootfs/system/etc/resolv.conf rootfs/etc/resolv.conf

# 4. Hardlink/copy bionic libs into /system/lib64 (bionic linker's hardcoded
#    fallback path). We use cp -L (dereference) to avoid symlink-target
#    resolution issues inside the chroot.
#
#    The unpacked rootfs may already contain dangling symlinks under
#    /system/lib64/ (e.g. libclang_rt.hwasan-aarch64-android.so points at
#    a path outside the archive). cp -f refuses to write
#    *through* a dangling destination symlink, so rm -f the dest first.
#    `[ -e "$f" ]` skips dangling source symlinks via the same logic.
echo "[build-context] populating /system/lib64 with bionic libs"
mkdir -p rootfs/system/lib64
for f in rootfs/apex/com.android.runtime/lib64/bionic/*.so; do
    [ -e "$f" ] || continue
    name=$(basename "$f")
    rm -f "rootfs/system/lib64/$name"
    cp -f "$f" "rootfs/system/lib64/$name"
done
# libstdc++ → libc++ (NDK STL alias).
#
# NDK-compiled binaries link against libstdc++.so but on Android that's
# just an alias for libc++.so (which IS in the apex). Different Android
# versions ship libc++.so at different paths, so look in all three
# common locations.
LIBCXX=""
for cand in \
    rootfs/system/lib64/libc++.so \
    rootfs/apex/com.android.runtime/lib64/libc++.so \
    rootfs/apex/com.android.runtime/lib64/bionic/libc++.so; do
    if [[ -f "$cand" && -s "$cand" ]]; then
        LIBCXX="$cand"
        break
    fi
done
if [ -n "$LIBCXX" ]; then
    echo "[build-context] aliasing $LIBCXX as /system/lib64/libstdc++.so"
    # The chosen source may itself be rootfs/system/lib64/libc++.so (first
    # candidate) — never rm/cp that path over itself. rm -f first otherwise,
    # since cp -f refuses to write through a dangling destination symlink.
    rm -f rootfs/system/lib64/libstdc++.so
    cp -f "$LIBCXX" rootfs/system/lib64/libstdc++.so
    if [ "$LIBCXX" != "rootfs/system/lib64/libc++.so" ]; then
        rm -f rootfs/system/lib64/libc++.so
        cp -f "$LIBCXX" rootfs/system/lib64/libc++.so
    fi
else
    echo "[build-context] ERROR: Android rootfs needs arm64 libc++.so under /system/lib64 or /apex/com.android.runtime/lib64" >&2
    exit 1
fi

# 5. Show what we've assembled
echo "[build-context] context size:"
du -sh rootfs/
echo "[build-context] /data/local/tmp/:"
ls -la rootfs/data/local/tmp/

echo "[build-context] ready. The build host must run amd64 and arm64 stages. See ../../README.md."
