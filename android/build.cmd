@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" exit /b 2
if "%~2"=="" exit /b 2
if "%~3"=="" exit /b 2
if "%~4"=="" exit /b 2
set "output=%~f1"
set "scratch=%~f2\android"
set "version=%~4"
set "apk=Ceratops-Claude-Relay-%version%.apk"
for /f "delims=" %%v in ('node -e "const parts=process.argv[1].split('.').map(Number);if(parts.length!==3||parts.some(x=>!Number.isInteger(x)||x<0||x>999))process.exit(1);console.log(parts[0]*1000000+parts[1]*1000+parts[2])" "%version%"') do set "versionCode=%%v"
if not defined versionCode exit /b 2
set "tools=%ANDROID_HOME%\build-tools\36.0.0"
set "android=%ANDROID_HOME%\platforms\android-36\android.jar"
if not exist "%android%" exit /b 1
if not exist "%tools%\d8.bat" exit /b 1
if exist "%scratch%\classes" exit /b 2
mkdir "%scratch%\classes" || exit /b 1
curl.exe -fsS "https://repo.maven.apache.org/maven2/com/google/zxing/core/3.5.4/core-3.5.4.jar" -o "%scratch%\zxing.jar" || exit /b 1
curl.exe -fsS "https://raw.githubusercontent.com/zxing/zxing/zxing-3.5.4/LICENSE" -o "%scratch%\ZXing-LICENSE.txt" || exit /b 1
curl.exe -fsS "https://raw.githubusercontent.com/zxing/zxing/zxing-3.5.4/NOTICE" -o "%scratch%\ZXing-NOTICE.txt" || exit /b 1
node -e "if (require('crypto').createHash('sha256').update(require('fs').readFileSync(process.argv[1])).digest('hex') !== '71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13') throw Error('Unexpected ZXing download')" "%scratch%\zxing.jar" || exit /b 1
javac --release 8 -encoding UTF-8 -cp "%android%;%scratch%\zxing.jar" -d "%scratch%\classes" *.java || exit /b 1
jar cf "%scratch%\app.jar" -C "%scratch%\classes" . || exit /b 1
call "%tools%\d8.bat" --min-api 26 --lib "%android%" --output "%scratch%" "%scratch%\app.jar" "%scratch%\zxing.jar" || exit /b 1
"%tools%\aapt2.exe" link -I "%android%" --manifest AndroidManifest.xml --version-name "%version%" --version-code %versionCode% -o "%scratch%\base.apk" || exit /b 1
jar uf "%scratch%\base.apk" -C "%scratch%" classes.dex -C "%~dp0.." LICENSE -C "%scratch%" ZXing-LICENSE.txt -C "%scratch%" ZXing-NOTICE.txt || exit /b 1
"%tools%\zipalign.exe" -f 4 "%scratch%\base.apk" "%scratch%\aligned.apk" || exit /b 1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Sign-Apk.ps1" -UnsignedApk "%scratch%\aligned.apk" -SignedApk "%scratch%\signed.apk" -ApkSigner "%tools%\apksigner.bat" -TemporaryRoot "%scratch%" || exit /b 1
if not exist "%output%" mkdir "%output%" || exit /b 1
move /y "%scratch%\signed.apk" "%output%\%apk%" || exit /b 1
rmdir /s /q "%scratch%\classes" || exit /b 1
del "%scratch%\app.jar" "%scratch%\base.apk" "%scratch%\aligned.apk" "%scratch%\classes.dex" "%scratch%\zxing.jar" "%scratch%\ZXing-LICENSE.txt" "%scratch%\ZXing-NOTICE.txt" || exit /b 1
rmdir "%scratch%" || exit /b 1
node -e "const fs=require('node:fs');const [receipt,path]=process.argv.slice(1);fs.writeFileSync(receipt,JSON.stringify({schema:'ceratops-builder-output',status:'passed',installationArtifactPath:path,artifacts:[{path,type:'android-apk'}]}))" "%~f3" "%apk%"
