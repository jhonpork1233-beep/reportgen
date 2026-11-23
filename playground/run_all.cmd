@echo off
rem Runs every playground case one after another and shows what reportgen says.
rem Start it from the reportgen folder:  playground\run_all.cmd
setlocal enabledelayedexpansion
if not exist out\play mkdir out\play
set E=playground\01-employee
for %%c in (good negative-salary missing-fields extra-fields typo-in-key wrong-values no-awards-no-bonus many-projects broken) do (
  echo.
  echo ===== %%c
  uv run reportgen render %E% %E%\data\%%c.json -o out\play\%%c.pdf
  echo exit code: !errorlevel!
)
echo.
echo ===== plain html
uv run reportgen render playground\02-plain-html %E%\data\good.json -o out\play\plain.pdf
echo exit code: !errorlevel!
echo.
echo ===== mustache
uv run reportgen render playground\03-mustache %E%\data\good.json -o out\play\mustache.pdf
echo exit code: !errorlevel!
echo.
echo ===== locked down
uv run reportgen render playground\04-locked-down %E%\data\good.json -o out\play\locked.pdf
echo exit code: !errorlevel!
echo.
echo ===== locked down with --strict
uv run reportgen render playground\04-locked-down %E%\data\good.json -o out\play\locked-strict.pdf --strict
echo exit code: !errorlevel!
echo.
echo The PDFs and the DATA_unusedvalue.md reports are in out\play
endlocal
