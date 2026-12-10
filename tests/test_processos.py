import ast
import unittest
from pathlib import Path

PACOTE = Path(__file__).resolve().parents[1] / "leis"
CHAMADAS_SUBPROCESS = {"run", "Popen", "call", "check_call", "check_output"}
CHAMADAS_PROIBIDAS = {("os", "system"), ("os", "popen"), ("os", "startfile"), ("os", "spawnl"),
                      ("os", "spawnv"), ("asyncio", "create_subprocess_exec"),
                      ("asyncio", "create_subprocess_shell")}


def _chamadas(arvore):
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute) \
                and isinstance(no.func.value, ast.Name):
            yield no, no.func.value.id, no.func.attr


class TestSubprocessosSemJanela(unittest.TestCase):
    def test_toda_chamada_subprocess_do_pacote_passa_creationflags(self):
        faltando = []
        for arquivo in PACOTE.rglob("*.py"):
            arvore = ast.parse(arquivo.read_text(encoding="utf-8-sig"), str(arquivo))
            for no, modulo, nome in _chamadas(arvore):
                local = f"{arquivo.relative_to(PACOTE.parent)}:{no.lineno}"
                if (modulo, nome) in CHAMADAS_PROIBIDAS:
                    faltando.append(f"{local} {modulo}.{nome} (use subprocess + SEM_JANELA)")
                if modulo == "subprocess" and nome in CHAMADAS_SUBPROCESS and not any(
                        k.arg == "creationflags" for k in no.keywords):
                    faltando.append(f"{local} subprocess.{nome} sem creationflags")
        self.assertEqual(faltando, [])

    def test_analise_detecta_chamada_sem_creationflags(self):
        arvore = ast.parse("import subprocess\nsubprocess.run(['curl.exe'])\n")
        no, modulo, nome = next(_chamadas(arvore))
        self.assertEqual((modulo, nome), ("subprocess", "run"))
        self.assertFalse(any(k.arg == "creationflags" for k in no.keywords))


if __name__ == "__main__":
    unittest.main()
