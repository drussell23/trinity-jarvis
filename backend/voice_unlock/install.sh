#!/bin/bash
#
# JARVIS Voice Unlock Installation Script
# ======================================
#

set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$(dirname "$(dirname "$SCRIPT_DIR")")"
USER_NAME=$(whoami)
. "$PROJECT_ROOT/scripts/lib/state_dirs.sh"
jarvis_state_dirs --ensure JARVIS_DATA_DIR
VOICE_UNLOCK_DIR="$JARVIS_DATA_DIR/voice_unlock"

echo "🚀 JARVIS Voice Unlock Installation"
echo "==================================="
echo

# Check if running on macOS
if [[ "$OSTYPE" != "darwin"* ]]; then
    echo "❌ This script is for macOS only"
    exit 1
fi

# Check Python version
PYTHON_VERSION=$(python3 --version 2>&1 | awk '{print $2}')
echo "✓ Python version: $PYTHON_VERSION"

# Create necessary directories
echo "Creating directories..."
mkdir -p "$VOICE_UNLOCK_DIR"/{models,logs,audit}
mkdir -p "$VOICE_UNLOCK_DIR/proximity_voice_auth/models"

# Install Python dependencies
echo "Installing Python dependencies..."
cd "$PROJECT_ROOT"
# JARVIS's one venv (backend/core/state_dirs.py --venv; JARVIS_VENV_DIR
# overrides), the interpreter the LaunchAgent below runs -- not a second venv
# inside the checkout.
VENV_DIR="$(python3 -I "$PROJECT_ROOT/backend/core/state_dirs.py" --venv)"
if [ ! -x "$VENV_DIR/bin/python" ]; then
    echo "Creating virtual environment at $VENV_DIR..."
    python3 -m venv "$VENV_DIR"
fi
PY="$(jarvis_venv_python)"

echo "Installing requirements..."
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r backend/voice_unlock/requirements.txt

# Additional ML dependencies
"$PY" -m pip install scikit-learn joblib numpy scipy librosa sounddevice

# Install proximity service
echo "Building proximity service..."
cd "$SCRIPT_DIR/proximity_voice_auth/swift"
swift build -c release

# Copy binary to bin directory
mkdir -p "$JARVIS_DATA_DIR/bin"
cp .build/release/ProximityService "$JARVIS_DATA_DIR/bin/"

# Install LaunchAgent
echo "Installing LaunchAgent..."
PLIST_SRC="$SCRIPT_DIR/com.jarvis.voiceunlock.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/com.jarvis.voiceunlock.plist"

# The plist is a template: fill in this user's interpreter, checkout and log
# folder (StateDirs' data folder, made above). Paths are escaped for sed and
# XML; a placeholder left unfilled means a template this script does not know,
# so nothing is installed.
_plist_value() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/[|\&]/\\&/g'; }
RENDERED="$(sed -e "s|@JARVIS_PYTHON@|$(_plist_value "$PY")|g" \
                -e "s|@JARVIS_CHECKOUT@|$(_plist_value "$PROJECT_ROOT")|g" \
                -e "s|@VOICE_UNLOCK_LOG_DIR@|$(_plist_value "$VOICE_UNLOCK_DIR/logs")|g" "$PLIST_SRC")"
if printf '%s' "$RENDERED" | grep -q '@[A-Z_]*@'; then
    echo "❌ $PLIST_SRC has a placeholder this installer does not fill; not installed" >&2
    exit 1
fi
mkdir -p "$(dirname "$PLIST_DEST")"
printf '%s\n' "$RENDERED" > "$PLIST_DEST"
plutil -lint "$PLIST_DEST" >/dev/null || { echo "❌ rendered plist is not valid" >&2; rm -f "$PLIST_DEST"; exit 1; }

# Load the agent
launchctl unload "$PLIST_DEST" 2>/dev/null || true
launchctl load "$PLIST_DEST"

# Create command line tool symlink
echo "Creating command line tool..."
# Under the machine's system prefix (scripts/lib/system_prefix.sh -> backend/core/host_tools.py).
. "$PROJECT_ROOT/scripts/lib/system_prefix.sh"
PREFIX_BIN="$(jarvis_system_prefix)/bin"
sudo ln -sf "$SCRIPT_DIR/jarvis_voice_unlock.py" "$PREFIX_BIN/jarvis-voice-unlock"
sudo chmod +x "$PREFIX_BIN/jarvis-voice-unlock"

# Set up permissions
echo "Setting up permissions..."
# Request microphone access
osascript -e 'tell application "System Events" to display dialog "JARVIS Voice Unlock needs microphone access. Please grant permission in System Preferences > Security & Privacy > Privacy > Microphone" buttons {"OK"} default button 1'

# Test installation
echo
echo "Testing installation..."
"$PY" -c "from backend.voice_unlock.ml import VoiceUnlockMLSystem; print('✓ ML system imported successfully')"
"$PY" -c "from backend.voice_unlock.config import get_config; print('✓ Configuration loaded successfully')"

echo
echo "✅ Installation complete!"
echo
echo "Usage:"
echo "  jarvis-voice-unlock enroll <username>  - Enroll a new user"
echo "  jarvis-voice-unlock test              - Test authentication"
echo "  jarvis-voice-unlock status            - Show system status"
echo "  jarvis-voice-unlock configure         - Configure settings"
echo
echo "The voice unlock service is now running in the background."
echo "Check logs at: $VOICE_UNLOCK_DIR/logs/"
echo
echo "To stop the service:"
echo "  launchctl unload ~/Library/LaunchAgents/com.jarvis.voiceunlock.plist"
echo
echo "To start the service:"
echo "  launchctl load ~/Library/LaunchAgents/com.jarvis.voiceunlock.plist"