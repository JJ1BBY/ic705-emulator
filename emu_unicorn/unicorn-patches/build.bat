@echo off
rem Builds unicorn.dll (ARM only) from work\unicorn\src into work\unicorn\<dir>:  build.bat <dir> [mode]
rem   mode (C-2.16):  (none)   MSVC /O2, as before
rem                   pgo-gen  MSVC /GL + /LTCG /GENPROFILE: an instrumented DLL that writes unicorn!N.pgc
rem                            (copy pgort140.dll from the MSVC bin folder next to it; see README, "Profile-guided builds")
rem                   pgo-use  the same objects linked with /LTCG /USEPROFILE (the .pgc files in <dir>)
rem                   ltcg     MSVC /GL + /LTCG without a profile
rem                   clang-pgo-gen  clang-cl (the LLVM of Visual Studio) -flto=thin -fprofile-instr-generate:
rem                            an instrumented DLL that writes the file named by LLVM_PROFILE_FILE (*.profraw)
rem                   clang-pgo-use  clang-cl -flto=thin -fprofile-instr-use=<dir>\unicorn.profdata
rem                            (llvm-profdata merge of the *.profraw; see README, "Profile-guided builds")
call "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul
set CMAKE="C:\Program Files\Microsoft Visual Studio\2022\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe"
set NINJA_DIR=C:\Program Files\Microsoft Visual Studio\2022\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja
set PATH=%NINJA_DIR%;%PATH%
cd /d %~dp0
if "%1"=="" goto usage
set COMMON=-G Ninja -DCMAKE_BUILD_TYPE=Release -DUNICORN_ARCH=arm -DUNICORN_BUILD_TESTS=OFF
set GL="-DCMAKE_C_FLAGS_RELEASE=/O2 /Ob2 /DNDEBUG /GL" "-DCMAKE_STATIC_LINKER_FLAGS_RELEASE=/LTCG"
if "%2"=="clang-pgo-gen" goto clang
if "%2"=="clang-pgo-use" goto clang
if "%2"=="" %CMAKE% -S src -B %1 %COMMON%
if "%2"=="ltcg" %CMAKE% -S src -B %1 %COMMON% %GL% "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO /LTCG"
if "%2"=="pgo-gen" %CMAKE% -S src -B %1 %COMMON% %GL% "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO /LTCG /GENPROFILE"
if "%2"=="pgo-use" %CMAKE% -S src -B %1 %COMMON% %GL% "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO /LTCG /USEPROFILE"
if errorlevel 1 exit /b 1
goto build

:clang
rem the "C++ Clang tools for Windows" component of Visual Studio (clang-cl, lld-link, llvm-lib, llvm-profdata)
set LLVM=%VCINSTALLDIR%Tools\Llvm\x64
if not exist "%LLVM%\bin\clang-cl.exe" goto nollvm
if not exist "%LLVM%\bin\lld-link.exe" goto nollvm
set CLANGRT=
for /d %%v in ("%LLVM%\lib\clang\*") do if exist "%%v\lib\windows\clang_rt.profile-x86_64.lib" set CLANGRT=%%v\lib\windows
if "%CLANGRT%"=="" goto nort
set LLVMB=%LLVM:\=/%/bin
set B=%~dp0%1
set B=%B:\=/%
set CLANG="-DCMAKE_C_COMPILER=%LLVMB%/clang-cl.exe" "-DCMAKE_LINKER=%LLVMB%/lld-link.exe" "-DCMAKE_AR=%LLVMB%/llvm-lib.exe"
if "%2"=="clang-pgo-use" goto clanguse
rem the profile runtime is copied into <dir> so that the linker flags hold no path with spaces
if not exist %1 mkdir %1
copy /y "%CLANGRT%\clang_rt.profile-x86_64.lib" %1\ >nul || exit /b 1
%CMAKE% -S src -B %1 %COMMON% %CLANG% "-DCMAKE_C_FLAGS_RELEASE=/O2 /Ob2 /DNDEBUG -flto=thin -fprofile-instr-generate" "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO /LIBPATH:%B% clang_rt.profile-x86_64.lib"
if errorlevel 1 exit /b 1
goto build
:clanguse
if not exist %1\unicorn.profdata goto noprof
%CMAKE% -S src -B %1 %COMMON% %CLANG% "-DCMAKE_C_FLAGS_RELEASE=/O2 /Ob2 /DNDEBUG -flto=thin -fprofile-instr-use=%B%/unicorn.profdata" "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO"
if errorlevel 1 exit /b 1

:build
%CMAKE% --build %1 -j 8
exit /b %errorlevel%

:usage
echo usage: build.bat ^<dir^> [ltcg ^| pgo-gen ^| pgo-use ^| clang-pgo-gen ^| clang-pgo-use]
exit /b 2
:nollvm
echo ERROR: clang-cl / lld-link not found in "%LLVM%\bin".
echo        clang-pgo-gen and clang-pgo-use need the "C++ Clang tools for Windows" component of
echo        Visual Studio 2022 (Visual Studio Installer, Individual components). Use pgo-gen / pgo-use instead.
exit /b 3
:nort
echo ERROR: clang_rt.profile-x86_64.lib not found under "%LLVM%\lib\clang\*\lib\windows".
echo        It comes with the "C++ Clang tools for Windows" component of Visual Studio 2022.
exit /b 3
:noprof
echo ERROR: %1\unicorn.profdata not found. Build with clang-pgo-gen and run
echo        training runs and llvm-profdata merge first (README, "Profile-guided builds").
exit /b 3
