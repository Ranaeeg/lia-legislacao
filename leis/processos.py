"""Flags comuns para subprocessos do pacote.

No Windows, toda chamada a subprocess deve passar ``creationflags=SEM_JANELA``: o servidor
da LIA roda sob pythonw (sem console), e um filho de console (curl.exe, cmd.exe de um
shim .cmd, powershell.exe, ollama.exe...) sem essa flag abriria uma janela de CMD visível.
Com CREATE_NO_WINDOW o filho ganha um console oculto, herdado pelos netos. Fora do
Windows o valor é 0 (sem efeito). O teste ``tests/test_processos.py`` garante o uso.
"""
import subprocess

SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)
