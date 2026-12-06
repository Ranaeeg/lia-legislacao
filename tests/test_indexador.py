import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from leis import config
from leis.indexador import classificar, dividir_dispositivos, indexar, parse_markdown


FIXTURES = Path(__file__).parent / "fixtures" / "indexador"
LEI_FEDERAL = "federal/leis-ordinarias/1990/lei-exemplo.md"
TOTAL_FIXTURES = 6


class TestMarkdown(unittest.TestCase):
    def test_cabecalho_simples_preserva_numero_e_aceita_crlf_e_bom(self):
        cab, corpo = parse_markdown(
            '\ufeff---\r\nnumero: 0080\r\ndata: 1990-02-03\r\n'
            'titulo: "Lei: \\"exemplo\\""\r\npublicacao: \'D\'\'Ávila\'\r\n'
            'revogada: false\r\nurn: null\r\n---\r\nArt. 1º Texto.\r\n'
        )
        self.assertEqual(cab, {
            "numero": "0080", "data": "1990-02-03", "titulo": 'Lei: "exemplo"',
            "publicacao": "D'Ávila", "revogada": False, "urn": None,
        })
        self.assertEqual(corpo, "Art. 1º Texto.\n")

    def test_constituicao_sem_cabecalho(self):
        texto = (FIXTURES / "fonte" / "constituicao.md").read_text(encoding="utf-8")
        self.assertEqual(parse_markdown(texto), ({}, texto))
        self.assertEqual(classificar("constituicao.md", {})["tipo"], "Constituição Federal")
        estadual = classificar(r"estaduais\BA\constituicao\1989\ce.md", {})
        self.assertEqual((estadual["tipo"], estadual["ano"]), ("Constituição Estadual", 1989))

    def test_municipio_derivado_do_slug_quando_cabecalho_omite_nome(self):
        dados = classificar("municipais/BA/araci/leis-ordinarias/2020/lei.md", {})
        self.assertEqual((dados["municipio"], dados["ano"]), ("Araci", 2020))

    def test_artigos_retem_paragrafos_e_referencias_e_recebem_secao(self):
        _, corpo = parse_markdown((FIXTURES / "fonte" / LEI_FEDERAL).read_text(encoding="utf-8"))
        dispositivos = dividir_dispositivos(corpo)
        self.assertEqual(
            [(d["ordem"], d["rotulo"], d["artigo"]) for d in dispositivos],
            [(0, "Preâmbulo", None), (1, "Art. 1º", "1"),
             (2, "Art. 1º-A", "1-A"), (3, "Art. 10", "10")],
        )
        self.assertIn("nos termos do art. 5º", dispositivos[1]["texto"])
        self.assertIn("Parágrafo único", dispositivos[1]["texto"])
        self.assertEqual(dispositivos[1]["titulo_secao"], "CAPÍTULO I — DISPOSIÇÕES GERAIS")
        self.assertEqual(dispositivos[3]["titulo_secao"], "CAPÍTULO II — DISPOSIÇÕES FINAIS")

    def test_artigos_sem_negrito_e_com_negrito_parcial(self):
        dispositivos = dividir_dispositivos(
            "Art. 1o Texto, nos termos do art. 5º.\nArt. 2º - Texto.\n"
            "**Art**. 3º - Texto.\n**Art. 4º -** Texto."
        )
        self.assertEqual([d["artigo"] for d in dispositivos], ["1", "2", "3", "4"])
        self.assertEqual(dispositivos[0]["rotulo"], "Art. 1º")

    def test_artigo_sem_texto_na_mesma_linha_com_crlf(self):
        dispositivos = dividir_dispositivos("Art. 1º\r\nTexto do artigo.\r\n")
        self.assertEqual([d["artigo"] for d in dispositivos], ["1"])

    def test_lei_8112_encaminha_cabecalhos_aos_artigos_90_a_92(self):
        corpo = (FIXTURES / "lei-8112-arts-90-92.md").read_text(encoding="utf-8")
        artigos = [d for d in dividir_dispositivos(corpo) if d["artigo"] in {"90", "91", "92"}]
        prefixo = "TÍTULO III — DOS DIREITOS E VANTAGENS / CAPÍTULO IV — DAS LICENÇAS / "
        self.assertEqual(
            [(d["artigo"], d["titulo_secao"]) for d in artigos],
            [
                ("90", prefixo + "Seção VI — Da Licença para Capacitação"),
                ("91", prefixo + "Seção VII — Da Licença para Tratar de Interesses Particulares"),
                ("92", prefixo + "Seção VIII — Da Licença para o Desempenho de Mandato Classista"),
            ],
        )
        self.assertEqual(artigos[0]["texto"], "**Art. 90.** (VETADO).")
        self.assertTrue(artigos[1]["texto"].endswith("de 4/9/2001)*"))
        for artigo in artigos:
            self.assertNotIn("#####", artigo["texto"])

    def test_lei_complementar_da_bahia_muda_de_capitulo_e_preserva_inciso(self):
        corpo = (FIXTURES / "ba-lc-48-arts-1-2.md").read_text(encoding="utf-8")
        primeiro, segundo = [d for d in dividir_dispositivos(corpo) if d["artigo"]]
        self.assertEqual(primeiro["titulo_secao"], "CAPÍTULO I — DO OBJETO E DO ÂMBITO DE APLICAÇÃO")
        self.assertNotIn("CAPÍTULO II", primeiro["texto"])
        self.assertEqual(
            segundo["titulo_secao"],
            "CAPÍTULO II — DAS MICRORREGIÕES DE SANEAMENTO BÁSICO / SEÇÃO I — Da Instituição",
        )
        self.assertIn("**I -** do Algodão", segundo["texto"])

    def test_lei_alteradora_preserva_artigo_citado_no_texto(self):
        corpo = (FIXTURES / "lei-7993-artigo-citado.md").read_text(encoding="utf-8")
        for citacao in ('"Art. 1º', '"**Art. 1º**', '“**Art. 1º**'):
            with self.subTest(citacao=citacao):
                dispositivos = dividir_dispositivos(corpo.replace('"Art. 1º', citacao))
                self.assertEqual([d["artigo"] for d in dispositivos], ["1", "2", "3", "4"])
                self.assertIn(citacao + " Fica limitado", dispositivos[0]["texto"])

    def test_rotulos_sem_markdown_compoem_hierarquia_sem_absorver_prosa(self):
        corpo = (
            "PARTE GERAL\nLIVRO I\nTÍTULO I — DOS DIREITOS\n"
            "**CAPÍTULO I**\n\n**DAS DISPOSIÇÕES GERAIS**\n"
            "Seção I — Do objeto\nSubseção I — Da finalidade\n"
            "Art. 1º Texto.\nI - CAPÍTULO I;\na) TÍTULO I;\n"
            "Seção II desta Lei disciplina a matéria.\nSeção civil\n"
            "CAPÍTULO II\nDa aplicação do regulamento\nArt. 2º Texto.\n"
        )
        primeiro, segundo = [d for d in dividir_dispositivos(corpo) if d["artigo"]]
        prefixo = "PARTE GERAL / LIVRO I / TÍTULO I — DOS DIREITOS / "
        self.assertEqual(
            primeiro["titulo_secao"],
            prefixo + "CAPÍTULO I — DAS DISPOSIÇÕES GERAIS / Seção I — Do objeto / Subseção I — Da finalidade",
        )
        self.assertEqual(segundo["titulo_secao"], prefixo + "CAPÍTULO II — Da aplicação do regulamento")
        self.assertEqual(
            primeiro["texto"],
            "Art. 1º Texto.\nI - CAPÍTULO I;\na) TÍTULO I;\n"
            "Seção II desta Lei disciplina a matéria.\nSeção civil",
        )

    def test_cabecalhos_markdown_genericos_passam_ao_proximo_artigo(self):
        corpo = "Art. 1º Texto.\n## Disposições\n### Vigência\nArt. 2º Texto.\n### Revisão\nArt. 3º Texto."
        dispositivos = dividir_dispositivos(corpo)
        self.assertEqual([d["texto"] for d in dispositivos], [
            "Art. 1º Texto.", "Art. 2º Texto.", "Art. 3º Texto.",
        ])
        self.assertEqual(
            [d["titulo_secao"] for d in dispositivos], [None, "Disposições / Vigência", "Disposições / Revisão"]
        )


class TestIndexacao(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.raizes = {nome: self.base / nome for nome in ("fonte", "extra")}
        for nome, raiz in self.raizes.items():
            shutil.copytree(FIXTURES / nome, raiz)
        self.db = self.base / "indice.sqlite"

    def indexar(self, **opcoes):
        return indexar(self.db, self.raizes, progresso=False, **opcoes)

    def consultar(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as con:
            return con.execute(sql, params).fetchall()

    def test_indexa_as_duas_raizes_e_fts_sem_acentos_pela_cli(self):
        origem = self.raizes["fonte"] / "federal"
        ignorado = origem / "leis-ordinarias" / "_indice"
        ignorado.mkdir()
        shutil.copyfile(self.raizes["fonte"] / LEI_FEDERAL, ignorado / "ignorado.md")
        shutil.copyfile(self.raizes["fonte"] / LEI_FEDERAL, ignorado.parent / "ignorado.txt")
        resultado = subprocess.run(
            [sys.executable, "-B", "-m", "leis", "indexar", "--db", str(self.db),
             "--fonte", str(self.raizes["fonte"]), "--extra", str(self.raizes["extra"])],
            cwd=config.PROJETO, capture_output=True, encoding="utf-8",
        )
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(self.consultar("SELECT COUNT(*) FROM normas"), [(TOTAL_FIXTURES,)])
        self.assertEqual(self.consultar(
            "SELECT municipio, raiz, peso, revogada FROM normas WHERE esfera='municipal' ORDER BY municipio"
        ), [("Araci", "fonte", config.PESOS["municipal"], None),
            ("Barra do Choça", "extra", config.PESOS["municipal_foco"], None)])
        self.assertEqual(self.consultar(
            "SELECT numero, ano, revogada FROM normas WHERE caminho=?", (LEI_FEDERAL,)
        ), [("0080", 1990, 0)])
        for tabela in ("normas_fts", "dispositivos_fts"):
            self.assertEqual(self.consultar(f"SELECT COUNT(*) FROM {tabela} WHERE {tabela} MATCH ?",
                                            ("licitacao",)), [(1,)])
        self.assertEqual(self.consultar("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.consultar("SELECT valor FROM meta WHERE chave='normas'"),
                         [(str(TOTAL_FIXTURES),)])

    def test_incremental_pula_atualiza_e_remove_artigos_do_fts(self):
        self.assertEqual(self.indexar()["novos"], TOTAL_FIXTURES)
        estatisticas = self.indexar()
        self.assertEqual([estatisticas[k] for k in ("novos", "atualizados", "removidos")], [0, 0, 0])
        self.assertEqual(estatisticas["inalterados"], TOTAL_FIXTURES)
        arquivo = self.raizes["fonte"] / LEI_FEDERAL
        revisado = arquivo.read_text(encoding="utf-8").replace("licitação", "fiscalização")
        arquivo.write_text(revisado.replace("revogada: false", "revogada: true"), encoding="utf-8")
        self.assertEqual(self.indexar()["atualizados"], 1)
        self.assertEqual(self.consultar("SELECT revogada FROM normas WHERE caminho=?", (LEI_FEDERAL,)),
                         [(1,)])
        self.assertEqual(self.consultar(
            "SELECT COUNT(*) FROM dispositivos_fts WHERE dispositivos_fts MATCH 'licitacao'"
        ), [(0,)])
        self.assertEqual(self.consultar(
            "SELECT COUNT(*) FROM dispositivos_fts WHERE dispositivos_fts MATCH 'fiscalizacao'"
        ), [(1,)])
        arquivo.unlink()
        self.assertEqual(self.indexar()["removidos"], 1)
        self.assertEqual(self.consultar(
            "SELECT COUNT(*) FROM dispositivos_fts WHERE dispositivos_fts MATCH 'fiscalizacao'"
        ), [(0,)])
        self.assertEqual(self.consultar("PRAGMA foreign_key_check"), [])

    def test_arquivo_ilegivel_avisa_e_preserva_ultima_versao(self):
        self.indexar()
        arquivo = self.raizes["fonte"] / LEI_FEDERAL
        arquivo.write_bytes(b"\xff")
        with self.assertLogs("leis.indexador", level="WARNING") as mensagens:
            estatisticas = self.indexar()
        self.assertIn(LEI_FEDERAL, mensagens.output[0])
        self.assertEqual((estatisticas["erros"], estatisticas["removidos"]), (1, 0))
        self.assertEqual(self.consultar("SELECT COUNT(*) FROM normas"), [(TOTAL_FIXTURES,)])

    def test_reindexacao_completa_respeita_o_recorte(self):
        self.indexar()
        arquivo = self.raizes["fonte"] / LEI_FEDERAL
        arquivo.unlink()
        resultado = self.indexar(pastas=("municipais/BA",), completo=True)
        self.assertEqual((resultado["atualizados"], resultado["removidos"]), (2, 0))
        self.assertEqual(self.consultar("SELECT COUNT(*) FROM normas"), [(TOTAL_FIXTURES,)])

    def test_extra_tem_prioridade_quando_o_caminho_coincide(self):
        self.indexar()
        copia = self.raizes["extra"] / LEI_FEDERAL
        copia.parent.mkdir(parents=True)
        shutil.copyfile(self.raizes["fonte"] / LEI_FEDERAL, copia)
        self.assertEqual(self.indexar()["atualizados"], 1)
        self.assertEqual(self.consultar("SELECT raiz FROM normas WHERE caminho=?", (LEI_FEDERAL,)),
                         [("extra",)])
        self.assertEqual(self.indexar()["inalterados"], TOTAL_FIXTURES)
        copia.unlink()
        self.assertEqual(self.indexar()["atualizados"], 1)
        self.assertEqual(self.consultar("SELECT raiz FROM normas WHERE caminho=?", (LEI_FEDERAL,)),
                         [("fonte",)])
