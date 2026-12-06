@echo off
cd /d "%~dp0"
rem Abre a LIA. O servidor roda em segundo plano (sem janela) e e reaproveitado se ja estiver ativo.
start "" pythonw -m leis app %*
