from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from leis import config


class BuscaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pasta = tempfile.TemporaryDirectory()
        cls.addClassCleanup(pasta.cleanup)
        cls.db = Path(pasta.name) / "busca.db"
        con = sqlite3.connect(cls.db)
        try:
            con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
            cls._popular(con)
            con.commit()
        finally:
            con.close()

    @staticmethod
    def _popular(con):
        linhas = [
            (1, "municipal", "BA", "Barra do Choça", "barra-do-choca", "Lei Ordinária",
             "leis-ordinarias", "123", 2019, "Lei Municipal 123", 0, 3.0),
            (2, "municipal", "BA", "Salvador", "salvador", "Lei Ordinária",
             "leis-ordinarias", "123", 2019, "Lei Municipal de Salvador 123", 1, 1.5),
            (3, "estadual", "BA", None, None, "Lei Ordinária",
             "leis-ordinarias", "14184", 2020, "Lei Estadual 14184", None, 2.0),
            (4, "federal", None, None, None, "Lei Ordinária",
             "leis-ordinarias", "8.666", 1993, "Lei Federal 8.666/1993", 1, 1.8),
            (5, "federal", None, None, None, "Constituição Federal",
             "constituicao", None, 1988, "Constituição Federal", 0, 2.5),
            (6, "federal", None, None, None, "Lei Complementar",
             "leis-complementares", "101", 2000, "Lei Complementar 101", 0, 1.8),
            (7, "federal", None, None, None, "Decreto-Lei",
             "decretos-lei", "2848", 1940, "Decreto-Lei 2848", 0, 1.8),
            (8, "municipal", "BA", "Barra do Choça", "barra-do-choca", "Lei Orgânica",
             "lei-organica", None, None, "Lei Orgânica de Barra do Choça", 0, 3.0),
        ]
        for ident, *campos, titulo, revogada, peso in linhas:
            con.execute(
                """INSERT INTO normas (
                    id, caminho, raiz, esfera, uf, municipio, municipio_slug, tipo,
                    tipo_slug, numero, ano, titulo, revogada, peso, fonte, texto, sha256, indexado_em
                ) VALUES (?, ?, 'extra', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'teste', '2026-01-01')""",
                (ident, f"norma-{ident}.md", *campos, titulo, revogada, peso,
                 f"https://example.test/normas/{ident}", "Licitação pública" if ident <= 5 else titulo),
            )
        dispositivos = [
            (ident * 10, ident, 1, "Art. 37" if ident == 5 else "Art. 1º",
             "37" if ident == 5 else "1", "Licitação pública")
            for ident in range(1, 6)
        ]
        dispositivos.extend([
            (11, 1, 0, "Preâmbulo", None, "Texto inicial"),
            (12, 1, 3, "Art. 1º-A", "1-A", "Fiscalização do contrato"),
            (13, 1, 4, "Art. 2º", "2", "Encerramento"),
        ])
        con.executemany(
            "INSERT INTO dispositivos (id, norma_id, ordem, rotulo, artigo, texto) VALUES (?, ?, ?, ?, ?, ?)",
            dispositivos,
        )

    def setUp(self):
        from leis import busca

        self.busca = busca
        self.con = busca.conectar(self.db)
        self.addCleanup(self.con.close)

    def test_consulta_aceita_frase_prefixo_e_remove_stopwords(self):
        consulta = self.busca.montar_consulta_fts('de "licitação pública" com fiscal*')
        self.assertEqual(consulta, '"licitação pública" AND "fiscal"*')
        self.assertEqual(self.busca.montar_consulta_fts("de à às é"), "")
        self.assertEqual(self.busca.buscar(self.con, "de à às é"), [])
        self.assertEqual(self.busca.buscar(self.con, "fiscal*")[0]["artigo"], "1-A")

    def test_entrada_literal_nao_injeta_sintaxe_fts(self):
        for texto in ['"licitação', 'licitação-:()', 'AND OR NOT', '8.666/1993', '***', 'NEAR(x)', '""']:
            with self.subTest(texto=texto):
                for nivel in ("dispositivo", "norma"):
                    self.assertIsInstance(self.busca.buscar(self.con, texto, nivel=nivel), list)
        booleanos = self.busca.montar_consulta_fts("AND OR NOT", modo="ou")
        self.assertEqual(booleanos, '"AND" OR "OR" OR "NOT"')
        self.assertEqual(self.busca.buscar(self.con, "8.666/1993", nivel="norma")[0]["norma_id"], 4)

    def test_ranking_trechos_e_fallback_nos_dois_niveis(self):
        for nivel in ("dispositivo", "norma"):
            with self.subTest(nivel=nivel):
                resultados = self.busca.buscar(self.con, "licitacao inexistente", nivel=nivel, limite=2)
                self.assertEqual([r["norma_id"] for r in resultados], [1, 5])
                self.assertIn("[[Licitação]]", resultados[0]["trecho"])
                self.assertEqual(resultados[0]["fonte"], "https://example.test/normas/1")
                self.assertGreater(resultados[0]["pontuacao"], resultados[1]["pontuacao"])
        norma = self.busca.buscar(self.con, "salvador", nivel="norma")[0]
        self.assertIn("[[Salvador]]", norma["trecho"])
        self.assertEqual(self.busca.buscar(self.con, "licitacao", limite=0), [])
        self.assertEqual(len(self.busca.buscar(self.con, "licitação inexistente", esfera="municipal")), 2)

    def test_filtros_funcionam_em_conjunto_e_vigentes_inclui_situacao_desconhecida(self):
        for nivel in ("dispositivo", "norma"):
            resultados = self.busca.buscar(
                self.con, "licitação", esfera="municipal", uf="ba", municipio="Barra do Choça",
                tipo="leis-ordinarias", ano_de=2019, ano_ate=2019, vigentes=True, nivel=nivel,
            )
            self.assertEqual([r["norma_id"] for r in resultados], [1])
            vigentes = self.busca.buscar(self.con, "licitação", vigentes=True, nivel=nivel)
            self.assertEqual({r["norma_id"] for r in vigentes}, {1, 3, 5})
            self.assertEqual(self.busca.buscar(self.con, "licitação", ano_de=2021, nivel=nivel), [])

    def test_mescla_frase_proximidade_conjuncao_e_disjuncao(self):
        casos = (
            "desconto tributário",
            "tributário com desconto",
            "desconto " + "palavra " * 12 + "tributário",
            "desconto",
        )
        with closing(sqlite3.connect(self.db)) as escrita, escrita:
            escrita.executemany(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                   VALUES (1, ?, 'Artigo', ?, ?)""",
                [(ordem, str(ordem), texto) for ordem, texto in enumerate(casos, 20)],
            )
        resultados = self.busca.buscar(self.con, "desconto tributario", limite=4)
        self.assertEqual([item["artigo"] for item in resultados], ["20", "21", "22", "23"])
        pontos = [item["pontuacao"] for item in resultados]
        self.assertTrue(all(a > b for a, b in zip(pontos, pontos[1:])))

    def test_secao_pertence_ao_artigo_seguinte_e_nao_ao_vetado(self):
        with closing(sqlite3.connect(self.db)) as escrita, escrita:
            escrita.executemany(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, titulo_secao, texto)
                   VALUES (4, ?, ?, ?, ?, ?)""",
                [(2, "Art. 90", "90", None,
                  "**Art. 90.** (VETADO).\n\n##### Da Licença para Tratar de Interesses Particulares"),
                 (3, "Art. 91", "91", "Da Licença para Tratar de Interesses Particulares",
                  "**Art. 91.** A autoridade poderá autorizar o afastamento do servidor.")],
            )
        resultados = self.busca.buscar(
            self.con, "licenca para tratar de interesses particulares", esfera="federal",
        )
        self.assertEqual(resultados[0]["artigo"], "91")
        self.assertNotIn("90", [item["artigo"] for item in resultados])

    def test_ementa_desempata_artigos_com_textos_identicos(self):
        with closing(sqlite3.connect(self.db)) as escrita, escrita:
            escrita.execute("UPDATE normas SET ementa = 'Contratação emergencial' WHERE id = 7")
            escrita.executemany(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                   VALUES (?, 1, 'Art. 1º', '1', 'Contratação emergencial')""",
                [(6,), (7,)],
            )
        resultados = self.busca.buscar(self.con, "contratação emergencial", esfera="federal")
        self.assertEqual([item["norma_id"] for item in resultados], [7, 6])

    def test_nome_da_norma_com_tema_pontua_cobertura_em_metadados(self):
        with closing(sqlite3.connect(self.db)) as escrita, escrita:
            escrita.execute(
                """INSERT INTO normas (
                    id, caminho, raiz, esfera, uf, municipio, municipio_slug, tipo,
                    tipo_slug, titulo, peso, fonte, texto, sha256, indexado_em
                ) VALUES (9, 'resolucao.md', 'extra', 'municipal', 'BA',
                    'Barra do Choça', 'barra-do-choca', 'Resolução',
                    'resolucoes', 'Resolução nº 002/2022', 3.0,
                    'https://example.test/normas/9', 'Regimento Interno', 'teste', '2026-01-01')"""
            )
            escrita.executemany(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                   VALUES (?, 1, ?, ?, ?)""",
                [
                    (8, 'Art. 174', '174', 'O mandato do Prefeito é de quatro anos.'),
                    (9, 'Art. 384', '384',
                     'Conforme a Lei Orgânica, o mandato do Prefeito será observado.'),
                ],
            )
        resultados = self.busca.buscar(
            self.con, "lei organica mandato prefeito", municipio="barra-do-choca",
        )
        self.assertEqual((resultados[0]["norma_id"], resultados[0]["artigo"]), (8, "174"))

    def test_referencias_resolvem_tipo_esfera_e_municipio(self):
        for ref, ident in [
            (1, 1), ("1", 1), ("lei 8.666/1993", 4), ("lei nº 8666 de 1993", 4),
            ("LC 101/2000", 6), ("decreto-lei 2848/1940", 7), ("constituição", 5),
            ("CF art. 37", 5), ("lei orgânica barra do choça", 8), ("lei municipal 123/2019", 1),
            ("lei municipal 123/2019 barra do choça", 1), ("lei municipal 123/2019 Salvador", 2),
            ("lei estadual 14.184/2020", 3),
        ]:
            with self.subTest(ref=ref):
                self.assertEqual(self.busca.obter_norma(self.con, ref)["id"], ident)
        for ref in ("", "sem referência", "lei estadual 123/2019", "lei municipal 123/2019 município ausente"):
            self.assertIsNone(self.busca.obter_norma(self.con, ref))

    def test_artigo_e_contexto_respeitam_a_ordem_da_norma(self):
        dispositivo = self.busca.artigo(self.con, 1, "Art. 1º-a")
        self.assertEqual(dispositivo["id"], 12)
        self.assertEqual([r["id"] for r in self.busca.contexto(self.con, 12)], [10, 12, 13])
        self.assertEqual([r["id"] for r in self.busca.contexto(self.con, 12, vizinhos=0)], [12])
        self.assertEqual(self.busca.contexto(self.con, 999), [])
        self.assertIsNone(self.busca.artigo(self.con, 1, "37"))

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "leis", *args], cwd=config.PROJETO,
            env={**os.environ, "LEIS_DB": str(self.db), "PYTHONIOENCODING": "ascii",
                 "PYTHONDONTWRITEBYTECODE": "1"},
            encoding="utf-8", capture_output=True, check=False,
        )

    def test_cli_buscar_e_norma_no_terminal_e_em_json(self):
        resultado = self._cli("buscar", "licitação", "--limite", "1")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        for trecho in ("Lei Municipal 123", "municipal", "Art. 1º", "[[Licitação]]", "https://example.test/normas/1"):
            self.assertIn(trecho, resultado.stdout)
        resultado = self._cli("buscar", "licitação", "--normas", "--municipio", "barra-do-choca", "--json")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual([r["norma_id"] for r in json.loads(resultado.stdout)], [1])

        resultado = self._cli("norma", "CF art. 37")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn("Constituição Federal", resultado.stdout)
        self.assertIn("Licitação pública", resultado.stdout)
        resultado = self._cli("norma", "CF", "--artigo", "37", "--json")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(json.loads(resultado.stdout)["artigo"], "37")

    def test_cli_informa_artigo_ausente(self):
        resultado = self._cli("norma", "CF", "--artigo", "999")
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn("Artigo não encontrado", resultado.stderr)
