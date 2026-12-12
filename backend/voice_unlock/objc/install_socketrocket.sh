#!/bin/bash
# Install SocketRocket Framework for WebSocket support

# The checkout this script is in (before it changes folder below).
SCRIPT_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"

echo "Installing SocketRocket framework..."

# Create temp directory
TEMP_DIR="/tmp/socketrocket_build"
mkdir -p $TEMP_DIR
cd $TEMP_DIR

# Clone SocketRocket
echo "Cloning SocketRocket..."
git clone https://github.com/facebookincubator/SocketRocket.git
cd SocketRocket

# Build framework
echo "Building SocketRocket framework..."
xcodebuild -project SocketRocket.xcodeproj \
           -scheme SocketRocket-macOS \
           -configuration Release \
           -derivedDataPath build \
           ONLY_ACTIVE_ARCH=NO

# Find the built framework
FRAMEWORK_PATH=$(find build -name "SocketRocket.framework" -type d | grep -E "Release|Products" | head -1)

if [ -z "$FRAMEWORK_PATH" ]; then
    echo "Error: Could not find built framework"
    exit 1
fi

# Install framework, under the machine's system prefix
# (scripts/lib/system_prefix.sh -> backend/core/host_tools.py).
. "$SCRIPT_REPO/scripts/lib/system_prefix.sh"
PREFIX_LIB="$(jarvis_system_prefix)/lib" || exit 1
echo "Installing framework to $PREFIX_LIB..."
sudo mkdir -p "$PREFIX_LIB"
sudo cp -R "$FRAMEWORK_PATH" "$PREFIX_LIB/"

echo "SocketRocket framework installed successfully!"

# Cleanup
cd /
rm -rf $TEMP_DIR

echo "Installation complete."