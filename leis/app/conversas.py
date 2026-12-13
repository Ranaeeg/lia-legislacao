"""Persistência das conversas da LIA em JSON."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from threading import RLock
from uuid import uuid4

from leis import config


RESUMO = ("id", "titulo", "atualizada_em", "motor")
PALAVRAS_TITULO = 8
MAX_TITULO = 100


def agora():
    return datetime.now(timezone.utc).isoformat()


class Conversas:
    def __init__(self, pasta=None):
        self.pasta = Path(pasta) if pasta is not None else config.DADOS / "lia" / "conversas"
        self.lock = RLock()

    def _caminho(self, id_):
        if not re.fullmatch(r"[0-9a-f]{32}", id_):
            raise FileNotFoundError(id_)
        caminho = self.pasta / f"{id_}.json"
        if caminho.is_symlink():
            raise FileNotFoundError(id_)
        return caminho

    def _salvar(self, conversa):
        self.pasta.mkdir(parents=True, exist_ok=True)
        destino = self._caminho(conversa["id"])
        temporario = self.pasta / f"{uuid4().hex}.tmp"
        try:
            temporario.write_text(json.dumps(conversa, ensure_ascii=False, indent=2), encoding="utf-8")
            temporario.replace(destino)
        finally:
            temporario.unlink(missing_ok=True)
        return conversa

    def obter(self, id_):
        with self.lock:
            return json.loads(self._caminho(id_).read_text(encoding="utf-8"))

    def listar(self):
        with self.lock:
            resumos = []
            for arquivo in self.pasta.glob("*.json"):
                try:
                    conversa = self.obter(arquivo.stem)
                except FileNotFoundError:
                    continue
                resumos.append({campo: conversa[campo] for campo in RESUMO})
            return sorted(resumos, key=lambda c: c["atualizada_em"], reverse=True)

    def iniciar(self, id_, mensagem, motor, modelo=None):
        with self.lock:
            instante = agora()
            conversa = self.obter(id_) if id_ is not None else {
                "id": uuid4().hex,
                "titulo": " ".join(mensagem.split()[:PALAVRAS_TITULO])[:MAX_TITULO],
                "criada_em": instante,
                "mensagens": [],
            }
            conversa["motor"] = motor
            modelo_limpo = modelo.strip() if isinstance(modelo, str) else modelo
            if modelo_limpo:
                conversa["modelo"] = modelo_limpo
            else:
                conversa.pop("modelo", None)
            conversa["atualizada_em"] = instante
            conversa["mensagens"].append({"papel": "usuario", "texto": mensagem, "em": instante})
            return self._salvar(conversa)

    def finalizar(self, id_, motor, sessao, texto, etapas):
        with self.lock:
            conversa = self.obter(id_)
            if sessao:
                conversa.setdefault("sessoes", {})[motor] = sessao
            instante = agora()
            conversa["atualizada_em"] = instante
            conversa["mensagens"].append({
                "papel": "lia", "texto": texto, "em": instante, "etapas": etapas,
            })
            self._salvar(conversa)

    def renomear(self, id_, titulo):
        with self.lock:
            conversa = self.obter(id_)
            conversa.update(titulo=titulo, atualizada_em=agora())
            return self._salvar(conversa)

    def excluir(self, id_):
        with self.lock:
            self._caminho(id_).unlink()


_ROTULOS = {"usuario": "Você", "lia": "Lia"}


def exportar_md(conversa) -> str:
    """Gera um documento Markdown com o conteúdo da conversa."""
    linhas = [f"# {conversa['titulo']}", ""]
    detalhes = [f"Exportada em {datetime.now().strftime('%d/%m/%Y %H:%M')}",
                f"Criada em {_formatar_instante(conversa.get('criada_em'))}"]
    motor = conversa.get("motor")
    if motor:
        detalhes.append(f"Motor: {motor}" + (f" ({conversa['modelo']})" if conversa.get("modelo") else ""))
    linhas.append(" · ".join(detalhes))
    for mensagem in conversa.get("mensagens", []):
        papel = _ROTULOS.get(mensagem.get("papel"))
        if papel is None:
            continue
        linhas += ["", "---", "", f"**{papel}** · {_formatar_instante(mensagem.get('em'))}", ""]
        etapas = mensagem.get("etapas") or []
        if etapas:
            linhas.append("Etapas da consulta:\n" + "\n".join(f"- {etapa}" for etapa in etapas) + "\n")
        linhas.append((mensagem.get("texto") or "").strip() or "_(mensagem vazia)_")
    linhas += ["", "---", "", "_Conversa exportada pela LIA — Legislação com Inteligência Artificial._", ""]
    return "\n".join(linhas)


def _formatar_instante(valor):
    try:
        return datetime.fromisoformat(str(valor)).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return "—"
