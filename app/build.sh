#!/usr/bin/env bash
# Builds app/build/Skydive.app, the menu-bar app that starts and stops the demo, with the Command Line
# Tools' swiftc. The app runs this checkout (its path goes into Info.plist), so the .app can be moved.
set -euo pipefail
cd "$(dirname "$0")"
APP=build/Skydive.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -swift-version 5 -o "$APP/Contents/MacOS/Skydive" Skydive.swift
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Skydive</string>
  <key>CFBundleIdentifier</key><string>io.livekit.skydive-demo</string>
  <key>CFBundleExecutable</key><string>Skydive</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Sky listens to what you ask it to do on the screen.</string>
  <key>SkyRepo</key><string>$(cd .. && pwd -P)</string>
</dict>
</plist>
EOF
codesign -s - --force --deep "$APP"
echo "built $PWD/$APP"
