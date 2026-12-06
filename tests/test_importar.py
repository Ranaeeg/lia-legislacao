from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


PROJETO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "importar"
MUNICIPIO = Path("municipais/BA/barra-do-choca")


class TestImportar(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.raiz = Path(pasta.name)
        self.entrada = self.raiz / "entrada"
        self.entrada.mkdir()
        self.saida = self.raiz / "extra"

    def importar(self, *args, codigo=0):
        resultado = subprocess.run(
            [sys.executable, "-B", "-m", "leis", "importar", "--saida", str(self.saida),
             *map(str, args)],
            cwd=PROJETO,
            env={**os.environ, "LEIS_DADOS": str(self.raiz / "dados")},
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(resultado.returncode, codigo, resultado.stdout + resultado.stderr)
        return resultado.stdout

    def txt(self, nome, texto):
        caminho = self.entrada / nome
        caminho.write_text(texto, encoding="utf-8")
        return caminho

    def destino(self, tipo, ano, numero):
        return self.saida / MUNICIPIO / tipo / ano / f"{tipo}-{numero}-{ano}.md"

    def test_txt_gera_cabecalho_e_artigos_no_layout_da_base(self):
        self.importar(FIXTURES / "ordinaria.txt")
        caminho = self.destino("leis-ordinarias", "2019", "1234")
        texto = caminho.read_text(encoding="utf-8")
        for linha in (
            'titulo: "LEI Nº 1.234, DE 5 DE MARÇO DE 2019"',
            'tipo: "Lei Ordinária"', 'numero: "1234"', 'data: 2019-03-05',
            'ementa: "Dispõe sobre o acervo municipal."',
            'municipio: "Barra do Choça"', 'uf: "BA"', 'codigo_ibge: 2902906',
            'fonte: "arquivo local: ordinaria.txt"', 'revogada: null',
            'versao_texto: "importado de TXT"', '**Art. 1º** Fica instituído',
            '**Art. 2º-A** — A consulta', '**Art. 10** Esta Lei',
        ):
            self.assertIn(linha, texto)
        self.assertRegex(texto, r"(?m)^baixado_em: \d{4}-\d{2}-\d{2}$")

    def test_html_pula_preambulo_e_usa_url_informada(self):
        url = "https://example.org/lei/10"
        self.importar(FIXTURES / "complementar.html", "--fonte-url", url)
        texto = self.destino("leis-complementares", "2010", "10").read_text(encoding="utf-8")
        self.assertIn('ementa: "Institui a organização do acervo & da biblioteca."', texto)
        self.assertIn(f'fonte: "{url}"', texto)
        self.assertIn('data: 2010-10-10', texto)
        self.assertIn('**Art. 1º** A biblioteca', texto)
        self.assertNotIn("informação que não integra a lei", texto)

    def test_docx_preserva_ano_explicito_sem_inventar_data(self):
        caminho = self.entrada / "ordinaria.docx"
        documento = Document()
        documento.add_paragraph("LEI MUNICIPAL Nº 123/2019")
        documento.add_paragraph("O PREFEITO MUNICIPAL promulga a seguinte lei.")
        documento.add_paragraph("Art. 1º Fica criado o acervo.")
        documento.save(caminho)
        relatorio = self.importar(caminho)
        texto = self.destino("leis-ordinarias", "2019", "123").read_text(encoding="utf-8")
        self.assertIn('data: null', texto)
        self.assertIn('ementa: null', texto)
        self.assertIn('versao_texto: "importado de DOCX"', texto)
        self.assertIn('data, ementa', relatorio)

    def test_pdf_com_texto_e_pdf_sem_texto(self):
        caminho = self.entrada / "decreto.pdf"
        escritor = PdfWriter()
        pagina = escritor.add_blank_page(width=600, height=800)
        pagina[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({
                NameObject("/F1"): DictionaryObject({
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                    NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
                }),
            }),
        })
        conteudo = DecodedStreamObject()
        conteudo.set_data(
            b"BT /F1 12 Tf 30 750 Td "
            b"(DECRETO N\\272 045 DE 02 DE JANEIRO DE 2021) Tj "
            b"0 -20 Td (Institui o acervo.) Tj "
            b"0 -20 Td (Art. 1. A consulta e publica.) Tj ET"
        )
        pagina.replace_contents(conteudo)
        escritor.write(caminho)
        escaneado = PdfWriter()
        escaneado.add_blank_page(width=600, height=800)
        escaneado.write(self.entrada / "digitalizado.pdf")
        relatorio = self.importar(self.entrada)
        self.assertIn("digitalizado.pdf: precisa de OCR", relatorio)
        arquivos = list(self.saida.rglob("*.md"))
        self.assertEqual(arquivos, [self.destino("decretos", "2021", "045")])
        self.assertIn("data: 2021-01-02", arquivos[0].read_text(encoding="utf-8"))

    def test_lei_organica_sem_numero_e_ano_e_preservada_com_nulos(self):
        caminho = self.txt("organica.txt", "LEI ORGÂNICA DO MUNICÍPIO DE BARRA DO CHOÇA\n"
                           "Art. 1º O Município rege-se por esta Lei Orgânica.")
        relatorio = self.importar(caminho)
        arquivo, = (self.saida / MUNICIPIO / "lei-organica" / "sem-ano").glob("*.md")
        texto = arquivo.read_text(encoding="utf-8")
        self.assertIn('tipo: "Lei Orgânica"', texto)
        self.assertIn('numero: null', texto)
        self.assertIn('data: null', texto)
        self.assertIn('numero, data, ano, ementa', relatorio)

    def test_demais_tipos_e_data_invalida(self):
        tipos = {
            "EMENDA À LEI ORGÂNICA": "emendas-lei-organica",
            "RESOLUÇÃO": "resolucoes",
            "PORTARIA": "portarias",
            "DECRETO LEGISLATIVO": "decretos-legislativos",
        }
        for titulo, slug in tipos.items():
            self.txt(f"{slug}.txt", f"{titulo} Nº 5/2020, DE 30/02/2020\n"
                     "Dispõe sobre o acervo.\nArt. 1º Esta norma tem efeito imediato.")
        self.importar(self.entrada)
        for slug in tipos.values():
            self.assertIn("data: null", self.destino(slug, "2020", "5").read_text(encoding="utf-8"))

    def test_epigrafe_e_preambulo_quebrados_em_varias_linhas(self):
        caminho = self.txt("lei.txt", "LEI MUNICIPAL Nº\n"
                           "200, DE 3 DE\n"
                           "MAIO DE 2020\n\n"
                           "O PREFEITO MUNICIPAL faz saber que a Câmara\n"
                           "aprovou e ele sanciona a seguinte Lei:\n\n"
                           "Dispõe sobre a preservação\n"
                           "do acervo municipal.\n\n"
                           "Art. 1.º-A O acervo é público.")
        self.importar(caminho)
        texto = self.destino("leis-ordinarias", "2020", "200").read_text(encoding="utf-8")
        self.assertIn('data: 2020-05-03', texto)
        self.assertIn('ementa: "Dispõe sobre a preservação do acervo municipal."', texto)
        self.assertIn("**Art. 1º-A** O acervo é público.", texto)

    def test_pasta_ignora_leia_me_e_preserva_documentos_sem_identificacao(self):
        self.txt("LEIA-ME.txt", "Instruções da pasta.")
        self.txt("primeiro.txt", "Texto independente de uma norma.")
        self.txt("segundo.txt", "Texto independente de outra norma.")
        relatorio = self.importar(self.entrada)
        arquivos = list(self.saida.rglob("*.md"))
        self.assertEqual(len(arquivos), 2)
        self.assertNotIn("LEIA-ME.txt", relatorio)
        for arquivo in arquivos:
            texto = arquivo.read_text(encoding="utf-8")
            self.assertIn("titulo: null", texto)
            self.assertIn("tipo: null", texto)

    def test_ementa_pode_comecar_com_o_nome_de_um_tipo(self):
        caminho = self.txt("lei.txt", "LEI Nº 8/2019\n\n"
                           "Lei que institui o acervo municipal.\n\n"
                           "Art. 1º Fica instituído o acervo.")
        self.importar(caminho)
        texto = self.destino("leis-ordinarias", "2019", "8").read_text(encoding="utf-8")
        self.assertIn('ementa: "Lei que institui o acervo municipal."', texto)

    def test_dry_run_identico_e_atualizacao_com_aviso(self):
        caminho = self.txt("lei.txt", "LEI MUNICIPAL Nº 123/2019\nEmenta original.\nArt. 1º Texto.")
        self.importar(caminho, "--dry-run")
        self.assertFalse(self.saida.exists())
        self.importar(caminho)
        destino = self.destino("leis-ordinarias", "2019", "123")
        texto = destino.read_text(encoding="utf-8")
        destino.write_text(texto.replace(
            next(linha for linha in texto.splitlines() if linha.startswith("baixado_em:")),
            "baixado_em: 2020-01-01",
        ), encoding="utf-8")
        antes = destino.stat().st_mtime_ns
        self.assertIn("inalterado", self.importar(caminho))
        self.assertEqual(destino.stat().st_mtime_ns, antes)
        self.txt("lei.txt", "LEI MUNICIPAL Nº 123/2019\nEmenta alterada.\nArt. 1º Texto.")
        self.assertIn("atualizado", self.importar(caminho))
        self.assertIn("Ementa alterada.", destino.read_text(encoding="utf-8"))

    def test_arquivo_ilegivel_e_reportado_e_lote_continua(self):
        (self.entrada / "corrompido.pdf").write_bytes(b"arquivo invalido")
        relatorio = self.importar(self.entrada, FIXTURES / "ordinaria.txt", codigo=1)
        self.assertIn("corrompido.pdf", relatorio)
        self.assertTrue(self.destino("leis-ordinarias", "2019", "1234").is_file())


if __name__ == "__main__":
    unittest.main()
