#!/bin/sh
# Builds the managed-code cases (apk, dotnet) into bench/out/ in a throwaway Ubuntu container.
# Called by build.sh; can also be run on its own:  ./bench/build_managed.sh
set -eu
cd "$(dirname "$0")"
API_KEY="lmn_live_9fK2xQ7vR4tB8wZ1"
PRO_CODE="PRO-7Q4M-ZK2W"
LIC_KEY="KSTR-4H8P-M2XD-9QWN"
# tools image is cached, so rebuilding the cases is quick after the first time
PKGS="openjdk-21-jdk-headless aapt dalvik-exchange android-sdk-platform-23 apksigner zipalign dotnet-sdk-10.0 python3 python3-cryptography golang-go ca-certificates"
printf "FROM ubuntu:26.04\nRUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends %s && rm -rf /var/lib/apt/lists/*\n" "$PKGS" | docker build -q -t rebench-bench-managed - >/dev/null
docker run --rm -v "$PWD":/bench -w /bench -u 0 rebench-bench-managed sh -euc '
  rm -rf out/apk out/dotnet out/goagent build/apk build/dotnet build/goagent && mkdir -p out/apk out/dotnet out/goagent build/dotnet build/goagent

  # 7. apk: obfuscated names, secrets XORed with a keystream seeded from the package name,
  #    Pro code check mixed with the decrypted API key; a decoy key sits in strings.xml
  B=build/apk; AJ=/usr/lib/android-sdk/platforms/android-23/android.jar
  python3 src/gen_apk.py src/apk $B "'"$API_KEY"'" "'"$PRO_CODE"'" "https://sync.lumen-notes.invalid/v1/events"
  mkdir -p $B/gen $B/classes
  aapt package -f -m -J $B/gen -M $B/AndroidManifest.xml -S $B/res -I $AJ
  javac --release 8 -nowarn -cp $AJ -d $B/classes $(find $B/java $B/gen -name "*.java")
  dalvik-exchange --dex --output=$B/classes.dex $B/classes
  aapt package -f -M $B/AndroidManifest.xml -S $B/res -I $AJ -F $B/u.apk
  (cd $B && aapt add u.apk classes.dex >/dev/null)
  zipalign -f 4 $B/u.apk $B/a.apk
  keytool -genkeypair -keystore $B/ks -storepass android -alias k -keyalg RSA -keysize 2048 \
    -validity 3650 -dname "CN=Lumen Labs" -noprompt >/dev/null 2>&1
  apksigner sign --v4-signing-enabled false --ks $B/ks --ks-pass pass:android --out out/apk/lumen-notes-2.3.1.apk $B/a.apk

  # sanity: run the real check outside Android
  mkdir -p $B/t/com/lumen/notes/a
  printf "package com.lumen.notes.a;\npublic class T { public static void main(String[] x) { String p=\"com.lumen.notes\"; System.out.println(c.k(p)+\" \"+a.a(p,x[0])+\" \"+a.a(p,x[1])); } }\n" > $B/t/com/lumen/notes/a/T.java
  javac -cp $B/classes -d $B/classes $B/t/com/lumen/notes/a/T.java
  r=$(java -cp $B/classes com.lumen.notes.a.T "'"$PRO_CODE"'" "PRO-7Q4M-ZK2X")
  echo "apk check: $r"; [ "$r" = "'"$API_KEY"' true false" ]

  # 8. dotnet: key transform compared to an AES-encrypted resource, key derived from the assembly version
  D=build/dotnet; cp src/dotnet/* $D/
  python3 src/gen_dotnet.py "'"$LIC_KEY"'" 3.2.1.0 $D/lic.bin
  export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
  dotnet build $D -c Release -o $D/bin -v q -nologo >/dev/null
  cp $D/bin/KestrelLicense.dll $D/bin/KestrelLicense.runtimeconfig.json out/dotnet/
  dotnet out/dotnet/KestrelLicense.dll "'"$LIC_KEY"'"
  ! dotnet out/dotnet/KestrelLicense.dll KSTR-4H8P-M2XD-9QWM

  # 9. goagent: stripped Go binary, AES-256-GCM config, key = sha256 of a string built at runtime
  G=build/goagent
  python3 src/gen_go.py src/goagent/main.go.tmpl $G/main.go "wss://relay.nimbus-sync.invalid:8443/ws" "NB-7F3K-QX92-LL0Z"
  (cd $G && HOME=/tmp go mod init syncagent >/dev/null 2>&1 || true)
  (cd $G && HOME=/tmp GOCACHE=/tmp/gocache CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o ../../out/goagent/syncd .)
  r=0; ./out/goagent/syncd || r=$?; echo "goagent exit $r (2 = relay unreachable, expected)"; [ $r = 2 ]
  ! grep -a -q "nimbus-sync" out/goagent/syncd
  ! grep -a -q "NB-7F3K" out/goagent/syncd
  ! grep -a -q "nimbus:12288" out/goagent/syncd
  chown -R '"$(id -u):$(id -g)"' out build
'
ls -la out/apk out/dotnet out/goagent
