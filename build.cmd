@echo off
setlocal
cd /d "%~dp0"
set "tools=%ANDROID_HOME%\build-tools\36.0.0"
set "android=%ANDROID_HOME%\platforms\android-36\android.jar"
if not exist "%android%" exit /b 1
if not exist "%tools%\d8.bat" exit /b 1
if not exist ".keys" mkdir ".keys" || exit /b 1
if not exist ".dist" mkdir ".dist" || exit /b 1
if not exist ".tmp" mkdir ".tmp" || exit /b 1
if exist ".tmp\classes" rmdir /s /q ".tmp\classes"
mkdir ".tmp\classes" || exit /b 1
if not exist ".tmp\zxing.jar" curl.exe -fsS "https://repo.maven.apache.org/maven2/com/google/zxing/core/3.5.4/core-3.5.4.jar" -o ".tmp\zxing.jar" || exit /b 1
node -e "if (require('crypto').createHash('sha256').update(require('fs').readFileSync('.tmp/zxing.jar')).digest('hex') !== '71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13') throw Error('Unexpected ZXing download')" || exit /b 1
if not exist ".keys\android.pass" (
    if exist ".keys\android.p12" exit /b 1
    node -e "require('fs').writeFileSync('.keys/android.pass', require('crypto').randomBytes(32).toString('hex'), {flag:'wx'})" || exit /b 1
)
if not exist ".keys\android.p12" keytool -genkeypair -storetype PKCS12 -keystore ".keys\android.p12" -storepass:file ".keys\android.pass" -alias relay -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Ceratops Claude Relay" || exit /b 1
javac --release 8 -encoding UTF-8 -cp "%android%;.tmp\zxing.jar" -d ".tmp\classes" android\*.java || exit /b 1
jar cf ".tmp\app.jar" -C ".tmp\classes" . || exit /b 1
call "%tools%\d8.bat" --min-api 26 --lib "%android%" --output ".tmp" ".tmp\app.jar" ".tmp\zxing.jar" || exit /b 1
"%tools%\aapt2.exe" link -I "%android%" --manifest android\AndroidManifest.xml -o ".tmp\base.apk" || exit /b 1
jar uf ".tmp\base.apk" -C ".tmp" classes.dex || exit /b 1
"%tools%\zipalign.exe" -f 4 ".tmp\base.apk" ".tmp\aligned.apk" || exit /b 1
call "%tools%\apksigner.bat" sign --ks ".keys\android.p12" --ks-key-alias relay --ks-pass file:.keys\android.pass --v4-signing-enabled false --out ".tmp\signed.apk" ".tmp\aligned.apk" || exit /b 1
call "%tools%\apksigner.bat" verify --verbose ".tmp\signed.apk" || exit /b 1
move /y ".tmp\signed.apk" ".dist\Ceratops-Claude-Relay.apk" || exit /b 1
rmdir /s /q ".tmp\classes" || exit /b 1
del ".tmp\app.jar" ".tmp\base.apk" ".tmp\aligned.apk" ".tmp\classes.dex" ".tmp\zxing.jar" || exit /b 1
