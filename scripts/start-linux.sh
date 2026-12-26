#!/usr/bin/env bash
set -e
base=$(dirname "$(readlink -f -- "$0")")
export APPDIR="$base/runtime"
export PATH="$APPDIR/usr/bin:$PATH"
export GST_PLUGIN_SCANNER="$APPDIR/usr/bin/gst-plugin-scanner"
export GST_PLUGIN_SYSTEM_PATH_1_0="$APPDIR/usr/lib/gstreamer-1.0"
export GST_REGISTRY="$base/profile/gstreamer-registry.bin"
export WEBKIT_INJECTED_BUNDLE_PATH="$APPDIR/usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/injected-bundle"
exec "$APPDIR/AppRun" "$@"
