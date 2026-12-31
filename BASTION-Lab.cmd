@echo off
rem BASTION lab menu: double-click this file (or the "BASTION Lab" desktop shortcut).
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Simulation\tools\lab\Lab-Menu.ps1" %*
