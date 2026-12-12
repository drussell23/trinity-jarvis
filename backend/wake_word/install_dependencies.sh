#!/bin/bash

echo "🎤 Installing Wake Word Dependencies..."
echo "======================================"

# Check if we're in the right directory
if [ ! -f "config.py" ]; then
    echo "❌ Error: Please run this script from the wake_word directory"
    echo "   cd backend/wake_word && ./install_dependencies.sh"
    exit 1
fi

# Python dependencies
echo "📦 Installing Python packages..."
pip install --upgrade pip

# Core audio packages
pip install pyaudio webrtcvad noisereduce

# Wake word engines
echo "🎯 Installing wake word engines..."

# Porcupine (Free tier)
pip install pvporcupine

# Vosk (Offline speech recognition)
pip install vosk

# The Vosk model is not downloaded here. Its one reader,
# backend/voice/engines/vosk_engine.py, fetches it on first use into the folder
# it reads (under the data folder backend/core/state_dirs.py decides); a copy
# fetched here went to a folder nothing read.

# macOS specific setup
if [[ "$OSTYPE" == "darwin"* ]]; then
    echo "🍎 macOS detected - installing audio dependencies..."
    
    # Check for Homebrew
    if ! command -v brew &> /dev/null; then
        echo "❌ Homebrew not found. Please install Homebrew first:"
        echo "   /bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
        exit 1
    fi
    
    # Install PortAudio for PyAudio
    if ! brew list portaudio &> /dev/null; then
        echo "Installing PortAudio..."
        brew install portaudio
    else
        echo "✅ PortAudio already installed"
    fi
fi

echo ""
echo "✅ Wake word dependencies installed successfully!"
echo ""
echo "🎯 Next steps:"
echo "1. Start JARVIS: python3 unified_supervisor.py"
echo "2. Wake word detection will start automatically"
echo "3. Say 'Hey JARVIS' to activate!"
echo ""
echo "🔧 Configuration:"
echo "- Wake words can be customized via environment variables"
echo "- Set WAKE_WORDS='hey jarvis,jarvis,ok jarvis'"
echo "- Set WAKE_WORD_SENSITIVITY='medium' (very_low/low/medium/high/very_high)"
echo ""

# Make script executable for future use
chmod +x install_dependencies.sh