import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document

from leis import config, relatorios


class RelatoriosTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.db = self.pasta / "teste.db"
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
        self.con.execute("INSERT INTO meta VALUES ('indexado_em', '2026-01-02')")
        for norma in (
            (1, "federal", None, None, None, "Lei nº 55/2020", "leis-ordinarias", "55", 1.8, None),
            (2, "estadual", "BA", None, None, "Constituição Estadual", "constituicao", None, 2.0, 0),
            (3, "municipal", "BA", "Outro Município", "outro-municipio", "Lei nº 9/2020", "leis-ordinarias", "9", 1.5, 1),
            (4, "municipal", "BA", config.MUNICIPIO_FOCO_NOME, config.MUNICIPIO_FOCO, "Lei nº 7/2020", "leis-ordinarias", "7", 3.0, 0),
            (5, "federal", None, None, None, "Constituição Federal", "constituicao", None, 2.5, 0),
            (6, "estadual", "MG", None, None, "Norma de Minas", "leis-ordinarias", "6", 2.0, 0),
        ):
            id_, esfera, uf, municipio, slug, titulo, tipo_slug, numero, peso, revogada = norma
            artigo = "**Art. 2º** A educação é prioritária.\n\n§ 1º Texto integral."
            self.con.execute(
                """INSERT INTO normas
                   (id, caminho, raiz, esfera, uf, municipio, municipio_slug, titulo, tipo,
                    tipo_slug, numero, ano, peso, revogada, fonte, texto, ementa, sha256, indexado_em)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (id_, f"{id_}.md", "fonte", esfera, uf, municipio, slug, titulo,
                 "Lei Ordinária", tipo_slug, numero, 2020, peso, revogada,
                 f"https://example.org/normas/{id_}", artigo, "Organização do ensino.", "hash", "2026-01-02"),
            )
            self.con.execute(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                   VALUES (?, 1, 'Art. 2º', '2', ?)""", (id_, artigo),
            )
        self.con.commit()

    def test_dossie_ordena_esferas_e_constituicao_e_exporta_artigo_integral(self):
        dados = relatorios.dossie(self.con, "Educação", ["educação", "ensino"])
        md = relatorios.exportar_md(dados, self.pasta / "dossie.md").read_text(encoding="utf-8")
        posicoes = [md.index(f"## {titulo}") for titulo in (
            "Barra do Choça", "Outros municípios", "Estadual", "Federal", "Lacunas", "Análise jurídica",
        )]
        self.assertEqual(posicoes, sorted(posicoes))
        self.assertLess(md.index("### Constituição Federal"), md.index("### Lei nº 55/2020"))
        self.assertIn("### Constituição Estadual", md)
        self.assertIn("Lei nº 7/2020, art. 2º", md)
        self.assertIn("§ 1º Texto integral.", md)
        self.assertIn("https://example.org/normas/4", md)
        self.assertIn("não se aplicam a Barra do Choça", md)
        self.assertIn("2026-01-02", md)
        self.assertNotIn("Norma de Minas", md)
        self.assertEqual(md.count("Lei nº 7/2020, art. 2º"), 1)
        self.assertIn("<!-- ANALISE_JURIDICA: a ser preenchida pelo assistente com base estrita nos trechos acima -->", md)
        self.assertIn("não substitui parecer de advogado", md)

        docx = relatorios.exportar_docx(dados, self.pasta / "dossie.docx")
        doc = Document(docx)
        self.assertEqual(doc.paragraphs[0].style.name, "Title")
        self.assertEqual(len(doc.tables[0].rows), 6)
        self.assertEqual([c.text for c in doc.tables[0].rows[0].cells],
                         ["Título", "Esfera", "Ano", "Situação", "Link"])
        self.assertEqual([p.text for p in doc.paragraphs if p.style.name == "Heading 1"],
                         ["Barra do Choça", "Outros municípios da BA", "Estadual (BA)",
                          "Federal", "Lacunas", "Análise jurídica"])
        self.assertTrue(any(run.italic and "Lei nº 7/2020, art. 2º" in run.text
                            for p in doc.paragraphs for run in p.runs))
        self.assertIn("https://example.org/normas/4",
                      [rel.target_ref for rel in doc.part.rels.values() if rel.is_external])

    def test_consulta_sem_resultado_com_sintaxe_fts_lista_lacunas(self):
        with patch.object(relatorios, "_busca", None):
            dados = relatorios.dossie(self.con, 'inexistente":(*')
        caminho = relatorios.exportar_md(dados, self.pasta / "lacunas.md")
        md = caminho.read_text(encoding="utf-8")
        lacunas = md.split("## Lacunas", 1)[1].split("## Análise jurídica", 1)[0]
        for nome in ("Barra do Choça", "Estadual (BA)", "Federal"):
            self.assertIn(nome, lacunas)
        self.assertNotIn("## Outros municípios", md)

    def test_fallback_busca_artigos_e_ementas_e_aplica_limite(self):
        with patch.object(relatorios, "_busca", None):
            dados = relatorios.dossie(self.con, "Educação", ['educação":(*'], 1)
            ementas = relatorios.dossie(self.con, "Organização")
        federal = dados["secoes"]["Federal"]
        self.assertEqual([n["titulo"] for n in federal], ["Constituição Federal"])
        self.assertIn("§ 1º Texto integral.", federal[0]["artigos"][0]["texto"])
        norma = ementas["secoes"][config.MUNICIPIO_FOCO_NOME][0]
        self.assertEqual(norma["ementa"], "Organização do ensino.")
        self.assertEqual(norma["artigos"], [])

    def test_ficha_resume_primeira_frase_e_informa_situacao(self):
        dados = relatorios.ficha_norma(self.con, 3)
        md = relatorios.exportar_md(dados, self.pasta / "ficha.md").read_text(encoding="utf-8")
        self.assertIn("revogada", md)
        self.assertIn("Lei nº 9/2020, art. 2º", md)
        self.assertIn("A educação é prioritária.", md)
        self.assertNotIn("Texto integral", md)
        self.assertIn("Organização do ensino.", md)
        with self.assertRaises(LookupError):
            relatorios.ficha_norma(self.con, 999)

    def test_tema_sempre_participa_e_repeticoes_sao_descartadas(self):
        dados = relatorios.dossie(self.con, "Educação", [" educacao ", "inexistente"])
        self.assertEqual(dados["consultas"], ["Educação", "inexistente"])
        self.assertTrue(dados["secoes"]["Federal"])
        with self.assertRaisesRegex(ValueError, "não vazias"):
            relatorios.dossie(self.con, "Educação", [" "])

    def test_limita_artigos_por_norma_e_corta_norma_de_baixa_relevancia(self):
        self.con.execute("UPDATE dispositivos SET texto = 'Auxílio transporte' WHERE norma_id = 1")
        self.con.execute("UPDATE dispositivos SET texto = 'Transporte' WHERE norma_id = 5")
        self.con.executemany(
            """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
               VALUES (1, ?, ?, ?, 'Auxílio transporte')""",
            [(ordem, f"Art. {ordem + 1}", str(ordem + 1)) for ordem in range(2, 8)],
        )
        normas = relatorios.dossie(self.con, "Auxílio transporte")["secoes"]["Federal"]
        self.assertEqual([norma["id"] for norma in normas], [1])
        self.assertEqual(len(normas[0]["artigos"]), 4)

    def test_outros_municipios_tem_limite_proprio(self):
        for id_ in range(10, 17):
            self.con.execute(
                """INSERT INTO normas (id, caminho, raiz, esfera, uf, municipio_slug,
                                       titulo, texto, sha256, indexado_em)
                   VALUES (?, ?, 'fonte', 'municipal', 'BA', 'outro', ?, 'Educação', 'hash', '2026-01-02')""",
                (id_, f"{id_}.md", f"Norma {id_}"),
            )
            self.con.execute(
                """INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                   VALUES (?, 1, 'Art. 1º', '1', 'Educação')""", (id_,),
            )
        secoes = relatorios.dossie(self.con, "Educação")["secoes"]
        self.assertEqual(len(secoes[relatorios.OUTROS_MUNICIPIOS]), 5)
        self.assertEqual([n["id"] for n in secoes[config.MUNICIPIO_FOCO_NOME]], [4])

    def test_exporta_secao_interna_em_italico_e_junta_rotulo_ao_caput(self):
        self.con.execute(
            """UPDATE dispositivos SET titulo_secao = 'Da educação', texto = ?
               WHERE norma_id = 1""",
            ("**Art. 2º.**\n\nA educação é prioritária.\n##### Seção II\nTexto integral.",),
        )
        dados = relatorios.dossie(self.con, "Educação")
        md = relatorios.exportar_md(dados, self.pasta / "estrutura.md").read_text(encoding="utf-8")
        self.assertIn("*Da educação*\n\n**Art. 2º.** A educação é prioritária.", md)
        self.assertIn("\n\n*Seção II*\n\nTexto integral.", md)
        self.assertNotIn("#####", md)
        doc = Document(relatorios.exportar_docx(dados, self.pasta / "estrutura.docx"))
        paragrafos = {p.text: p for p in doc.paragraphs}
        for texto in ("Da educação", "Seção II"):
            self.assertTrue(paragrafos[texto].runs[0].italic)
        self.assertIn("Art. 2º. A educação é prioritária.", paragrafos)

    def test_cli_exporta_ambos_sem_sobrescrever_e_rejeita_referencia_ausente(self):
        env = dict(os.environ, LEIS_DB=str(self.db), PYTHONDONTWRITEBYTECODE="1")
        saida = self.pasta / "exportados"
        comando = [sys.executable, "-m", "leis", "dossie"]
        args = ["Educação Básica", "--consulta", "educação", "--formato", "ambos", "--saida", str(saida)]
        for _ in range(2):
            resultado = subprocess.run(comando + args, env=env, capture_output=True)
            self.assertEqual(resultado.returncode, 0, resultado.stderr.decode("utf-8"))
        arquivos = sorted(p.name for p in saida.iterdir())
        self.assertEqual(len(arquivos), 4)
        self.assertTrue(any(p.endswith("_educacao-basica-2.md") for p in arquivos))
        self.assertTrue(any(p.endswith("_educacao-basica-2.docx") for p in arquivos))
        subprocess.run(comando + ["--norma", "lei 7/2020", "--saida", str(saida)],
                       env=env, check=True, capture_output=True)
        erro = subprocess.run(comando + ["--norma", "999"], env=env, capture_output=True)
        self.assertNotEqual(erro.returncode, 0)
        self.assertIn("Norma não encontrada", erro.stderr.decode("utf-8"))
        self.assertNotIn(b"Traceback", erro.stderr)


if __name__ == "__main__":
    unittest.main()
