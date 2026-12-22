@echo off
setlocal
title Shenting COC Engine - Reference Profile R5
cd /d "%~dp0"

rem ============================================================
rem Reference Profile R5 (OPT-IN, not the product default).
rem
rem Default profile: start.bat  (no switches set) -> unchanged.
rem R1: FACT_WRITEBACK_ENABLED=1.
rem R2: + FACT_COMMIT_ENABLED=1  (needs WB=1: the commit call site
rem     lives at the end of the writeback hook).
rem R3: + ADJUDICATION_ENABLED=1  (conflict -> background decision,
rem     applied next round at pre_inject 0.5).
rem R4: + SCENE_SCOPED_ENTITIES=1  (present group = current scene
rem     family projection; read-time only, no state writes).
rem R5: + LOC_INTENT_PIPELINE=1  (move intent -> one trajectory from the
rem     full KP narrative -> no trajectory/not arrived = no write ->
rem     inject "current place" only after a context cut).
rem
rem Do NOT add these here:
rem   COC_STAGE_PIPELINE                           (placeholder)
rem   STATE_OWNER_AUDIT / STATE_OWNER_ENFORCE      (owner table retired)
rem
rem See docs/REFERENCE_PROFILE.md for the default vs reference table.
rem ============================================================
set "FACT_WRITEBACK_ENABLED=1"
set "FACT_COMMIT_ENABLED=1"
set "ADJUDICATION_ENABLED=1"
set "SCENE_SCOPED_ENTITIES=1"
set "LOC_INTENT_PIPELINE=1"

rem Force UTF-8 so JSON/prompt files never garble on Chinese Windows
set PYTHONUTF8=1

python main.py
echo.
echo Engine exited. Press any key to close.
pause >nul
