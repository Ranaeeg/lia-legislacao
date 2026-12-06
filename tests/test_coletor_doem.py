import contextlib
import io
import json
from pathlib import Path
import re
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from leis import cli, coletor_doem as doem
from leis.ocr import OcrIndisponivel, motor_ocr


FIXTURES = Path(__file__).parent / "fixtures" / "coletor"
PDF = FIXTURES / "doem_edicao_2080.pdf"


def html(nome):
    return (FIXTURES / f"doem_{nome}.html").read_text(encoding="utf-8")


def paginas_da_edicao(com_excertos=False):
    with PDF.open("rb") as arquivo:
        paginas = [p.extract_text() for p in PdfReader(arquivo).pages]
    if com_excertos:
        fixture = FIXTURES / "doem_edicao_2080_excertos.json"
        for numero, linhas in json.loads(fixture.read_text(encoding="utf-8"))["paginas"].items():
            paginas[int(numero) - 1] += "\n" + "\n".join(linhas)
    return paginas


def pdf_com_texto(paginas):
    writer = PdfWriter()
    nome = NameObject
    fonte = DictionaryObject({
        nome("/Type"): nome("/Font"), nome("/Subtype"): nome("/Type1"),
        nome("/BaseFont"): nome("/Helvetica"), nome("/Encoding"): nome("/WinAnsiEncoding"),
    })
    for texto in paginas:
        pagina = writer.add_blank_page(width=595, height=842)
        pagina[nome("/Resources")] = DictionaryObject({
            nome("/Font"): DictionaryObject({nome("/F1"): fonte}),
        })
        comandos = [b"BT /F1 10 Tf 12 TL 40 800 Td"]
        for linha in texto.splitlines():
            literal = linha.encode("cp1252", errors="replace").hex().encode("ascii")
            comandos.append(b"<" + literal + b"> Tj T*")
        comandos.append(b"ET")
        fluxo = DecodedStreamObject()
        fluxo.set_data(b"\n".join(comandos))
        pagina.replace_contents(fluxo)
    saida = io.BytesIO()
    writer.write(saida)
    return saida.getvalue()


class TestColetorDoem(unittest.TestCase):
    def test_busca_e_catalogo_reais(self):
        for nome, quantidade in [
            ("pesquisar_p1", 6), ("pesquisar_p303", 25),
            ("filtro_leis_p1", 5), ("filtro_leis_p9", 11),
        ]:
            with self.subTest(nome=nome):
                edicoes = doem.parse_busca(html(nome))
                self.assertEqual(len(edicoes), 5)
                self.assertEqual(sum(len(e.atos) for e in edicoes), quantidade)
        edicao = doem.parse_busca(html("pesquisar_p303"))[0]
        self.assertEqual((edicao.numero, edicao.ano, edicao.data), (2080, 10, "2018-01-08"))
        self.assertTrue(edicao.url_previsualizar.endswith("/" + edicao.codigo))
        self.assertEqual(edicao.atos[0]["caderno"], "Lei")
        cadernos = doem.parse_cadernos(html("filtro_leis_p9"))
        self.assertEqual([cadernos[x] for x in ("Lei", "Lei Complementar", "Decreto",
                                               "Resolução", "Portaria")], [29, 72, 17, 54, 40])
        self.assertNotIn("Lei Orgânica", cadernos)
        self.assertNotIn("Emenda", cadernos)

    def test_url_real_e_bloqueio_antes_da_rede(self):
        self.assertEqual(
            doem.extrair_url_pdf(html("previsualizar_o2NJmkVL")),
            "https://doem.org.br/ba/barradochoca/arquivos/download/"
            "06487cb54663a4177aa3c918c02dba04/72b81c81f3842ad82eeb7eedde915a1a.pdf",
        )
        for url in ("https://sai.io.org.br/x", "https://diario.io.org.br/x",
                    "https://doem.org.br.evil.test/x", "https://doem.org.br@evil.test/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                doem.ClienteDOEM(intervalo=0).baixar(url)

    def test_pdf_original_so_tem_rotulos_sem_corpo_das_leis(self):
        paginas = paginas_da_edicao()
        edicao = doem.parse_busca(html("pesquisar_p303"))[0]
        self.assertEqual(len(paginas), 15)
        self.assertIn("ÍNDICE", paginas[1])
        self.assertFalse(doem.separar_atos(paginas, edicao.atos[:3]))

    def test_separa_tres_leis_da_edicao_com_excertos_das_paginas_digitalizadas(self):
        edicao = doem.parse_busca(html("pesquisar_p303"))[0]
        atos = doem.separar_atos(paginas_da_edicao(com_excertos=True), edicao.atos[:3])
        self.assertEqual([(a.pagina_inicial, a.pagina_final) for a in atos], [(3, 4), (5, 5), (6, 7)])
        for numero, ato in zip((349, 350, 351), atos):
            self.assertTrue(ato.texto.startswith(f"LEI Nº {numero} DE 27 DE DEZEMBRO DE 2017"))
            self.assertIn("Art. 1º", ato.texto)
            self.assertNotIn(f"LEI Nº {numero + 1}", ato.texto)
            self.assertNotIn("EXONERAÇÃO", ato.texto)
        self.assertIn("Art. 8º", atos[0].texto)
        self.assertIn("Art. 5º", atos[2].texto)

    def test_separa_por_epigrafe_e_limite_de_outro_caderno(self):
        paginas = [
            "ÍNDICE DO DIÁRIO\nLEI\nLEI Nº 349 - A\nPREGÃO\nAVISO DE ABERTURA",
            "LEI N.º 0349\nArt. 1º Texto da primeira lei.\nEdic¸ ˜ao 2.080 — Ano 10",
            "Texto de continuação.\nLEI N° 350\nArt. 1º Texto da segunda lei."
            "\nAVISO DE ABERTURA\nConteúdo de outro caderno.",
        ]
        atos = doem.separar_atos(paginas, [
            {"caderno": "Lei", "titulo": "LEI Nº 349 - A"},
            {"caderno": "Lei", "titulo": "350/2018 - B"},
        ])
        self.assertEqual(len(atos), 2)
        self.assertTrue(atos[0].texto.startswith("LEI N.º 0349"))
        self.assertIn("Art. 1", atos[0].texto)
        self.assertNotIn("segunda lei", atos[0].texto)
        self.assertNotIn("Edic", atos[0].texto)
        self.assertNotIn("outro caderno", atos[1].texto)
        self.assertEqual([(a.pagina_inicial, a.pagina_final) for a in atos], [(2, 3), (3, 3)])

    def test_cli_dry_run_e_retomada_com_pdf_digitalizado(self):
        def baixar(url):
            if "/pesquisar" in url:
                return html("pesquisar_p303").encode()
            if "/previsualizar/" in url:
                return html("previsualizar_o2NJmkVL").encode()
            return PDF.read_bytes()

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as saida:
            raiz = Path(tmp)
            args = ["coletar-doem", "--saida", str(raiz / "extra"), "--cache", str(raiz / "cache"),
                    "--max-paginas", "1", "--intervalo", "0"]
            with patch.object(doem.ClienteDOEM, "baixar", side_effect=baixar) as rede, \
                    patch.object(doem, "ocr_pdf", side_effect=OcrIndisponivel("precisa de OCR")):
                self.assertEqual(cli.main([*args, "--dry-run"]), 0)
                self.assertIn("LEI Nº 349", saida.getvalue())
                self.assertEqual(list(raiz.iterdir()), [])
                self.assertTrue(all("/pesquisar" in chamada.args[0] for chamada in rede.call_args_list))
                self.assertEqual(cli.main(args), 1)
                self.assertEqual(rede.call_count, 7)
                rede.reset_mock()
                self.assertEqual(cli.main(args), 1)
                rede.assert_not_called()
            manifesto = json.loads((raiz / "manifesto.json").read_text(encoding="utf-8"))
            self.assertIn("precisa de OCR", json.dumps(manifesto, ensure_ascii=False))
            self.assertFalse(list(raiz.rglob("*.md")))

    def test_cli_grava_markdown_preserva_norma_e_retoma_pelo_manifesto(self):
        bruto = html("pesquisar_p303")
        bloco = re.split(r'<div class="box-diario"', bruto)[1]
        bloco = '<div class="box-diario"' + bloco
        bloco = bloco.replace("LEI N&ordm; 350", "REPUBLICAÇÃO: LEI N&ordm; 350")
        pdf = pdf_com_texto(paginas_da_edicao(com_excertos=True))

        def baixar(url):
            if url == doem.PESQUISA:
                return bruto.encode()
            if "/pesquisar?" in url:
                params = parse_qs(urlsplit(url).query)
                self.assertEqual(params["cadernos_id[]"], ["29", "72"])
                return bloco.encode() if params["page"] == ["1"] else b"<html></html>"
            if url.endswith("/o2NJmkVL"):
                return html("previsualizar_o2NJmkVL").encode()
            self.assertTrue(url.endswith(".pdf"))
            return pdf

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            raiz = Path(tmp)
            saida = raiz / "extra"
            pasta = saida / "municipais/BA/barra-do-choca/leis-ordinarias/2017"
            pasta.mkdir(parents=True)
            duplicado = pasta / "leis-ordinarias-0350-2017.md"
            duplicado.write_text("original", encoding="utf-8")
            args = ["coletar-doem", "--saida", str(saida), "--cache", str(raiz / "cache")]
            with patch.object(doem.ClienteDOEM, "baixar", side_effect=baixar) as rede:
                self.assertEqual(cli.main(args), 0)
                self.assertEqual(rede.call_count, 5)
                rede.reset_mock()
                with patch.object(doem, "_paginas_pdf", side_effect=AssertionError("já processado")):
                    self.assertEqual(cli.main(args), 0)
                rede.assert_not_called()
            lei = (pasta / "leis-ordinarias-349-2017.md").read_text(encoding="utf-8")
            self.assertIn('publicacao: "DOEM Edição 2.080 de 08/01/2018, p. 3-4"', lei)
            self.assertIn("data: 2017-12-27", lei)
            self.assertIn("codigo_ibge: 2902906", lei)
            self.assertIn(".pdf#page=3", lei)
            self.assertIn("**Art. 1º**", lei)
            self.assertEqual(duplicado.read_text(encoding="utf-8"), "original")
            manifesto = json.loads((raiz / "manifesto.json").read_text(encoding="utf-8"))
            atos = manifesto["saidas"][str(saida.resolve())]["edicoes"]["o2NJmkVL"]["atos"]
            self.assertEqual(sorted(ato["estado"] for ato in atos.values()),
                             ["duplicado", "gravado", "gravado"])
            self.assertEqual(next(a["revisao"] for a in atos.values() if a["estado"] == "duplicado"),
                             "republicação")

    def test_cli_ocr_real_leis_349_350_351_e_cache_por_pagina(self):
        try:
            motor_ocr()
        except OcrIndisponivel as erro:
            self.skipTest(str(erro))
        busca = html("pesquisar_p303")
        edicao = '<div class="box-diario"' + re.split(r'<div class="box-diario"', busca)[1]

        def baixar(url):
            if url == doem.PESQUISA:
                return busca.encode()
            if "/pesquisar?" in url:
                return edicao.encode()
            if "/previsualizar/" in url:
                return html("previsualizar_o2NJmkVL").encode()
            return PDF.read_bytes()

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as console:
            raiz = Path(tmp)
            cache = raiz / "cache"
            args = ["coletar-doem", "--saida", str(raiz / "extra"), "--cache", str(cache),
                    "--max-paginas", "1"]
            with patch.object(doem.ClienteDOEM, "baixar", side_effect=baixar) as rede:
                self.assertEqual(cli.main(args), 0, console.getvalue())
                rede.reset_mock()
                pasta = raiz / "extra/municipais/BA/barra-do-choca/leis-ordinarias/2017"
                for numero, paginas, abertura in [
                    (349, "3-4", "Fica autorizado o Município de Barra do Choça"),
                    (350, "5", "Fica criada a Escola Municipal Josenildo Leite"),
                    (351, "6-7", "Fica o chefe do Poder Executivo Municipal"),
                ]:
                    arquivo = pasta / f"leis-ordinarias-{numero}-2017.md"
                    markdown = arquivo.read_text(encoding="utf-8")
                    self.assertIn(f"LEI Nº {numero} DE 27 DE DEZEMBRO DE 2017", markdown)
                    self.assertIn(f'p. {paginas}"', markdown)
                    self.assertIn("**Art. 1º**", markdown)
                    self.assertIn(abertura, markdown)
                    self.assertNotRegex(markdown, rf"LEI N[Oº°] {numero + 1}")
                    self.assertIn(doem.VERSAO_OCR, markdown)
                    arquivo.unlink()
                self.assertTrue(list((cache / "ocr").glob("*-p3.txt")))
                with patch.object(doem, "ocr_pdf", side_effect=AssertionError("OCR já em cache")):
                    self.assertEqual(cli.main(args), 0, console.getvalue())
                rede.assert_not_called()

    def test_http_retenta_5xx_e_timeout_e_valida_cada_redirect(self):
        cliente = doem.ClienteDOEM(intervalo=0)
        sequencia = [(503, None, b""), URLError(TimeoutError()),
                     (302, "/ba/barradochoca/novo", b""), (200, None, b"ok")]
        with patch.object(cliente, "_urllib", side_effect=sequencia) as requisitar, \
                patch.object(doem.time, "sleep") as dormir:
            self.assertEqual(cliente.baixar(doem.PESQUISA), b"ok")
        self.assertEqual([chamada.args for chamada in dormir.call_args_list], [(1,), (2,)])
        self.assertEqual(requisitar.call_args.args, (f"{doem.BASE}/novo",))
        with patch.object(cliente, "_urllib", return_value=(302, "//sai.io.org.br/x", b"")) as rede:
            with self.assertRaises(ValueError):
                cliente.baixar(doem.PESQUISA)
            rede.assert_called_once_with(doem.PESQUISA)

    def test_curl_ssl_opcional_valida_location_antes_de_novo_pedido(self):
        cliente = doem.ClienteDOEM(intervalo=0, curl_ssl=True)
        resposta = Mock(returncode=0, stdout=b"\n302\nhttps://diario.io.org.br/x")
        with patch.object(cliente, "_urllib", side_effect=URLError(ssl.SSLError())), \
                patch.object(doem.subprocess, "run", return_value=resposta) as executar:
            with self.assertRaises(ValueError):
                cliente.baixar(doem.PESQUISA)
        executar.assert_called_once()
        comando = executar.call_args.args[0]
        self.assertEqual(comando[0], "curl.exe")
        self.assertEqual(comando[-1], doem.PESQUISA)
        self.assertNotIn("-L", comando)

    def test_ano_pode_vir_do_numero_mas_data_ausente_fica_nula(self):
        ato = doem.Ato("Decreto", "03/2017 - EXONERAÇÃO", "DECRETO Nº 03/2017\nArt. 1º Texto.", 8, 8)
        edicao = doem.parse_busca(html("pesquisar_p303"))[0]
        relativo, markdown = doem._documento(ato, edicao, f"{doem.BASE}/arquivo.pdf")
        self.assertEqual(relativo.name, "decretos-03-2017.md")
        self.assertIn("\ndata: null\n", markdown)
        self.assertIn("08/01/2018, p. 8", markdown)

class TestVarreduraDoem(unittest.TestCase):
    def test_indice_generico_recupera_varias_leis_sem_citacao_ou_ato_seguinte(self):
        paginas = [
            "ÍNDICE\nLEIS\nAVISO DE LICITAÇÃO",
            "LEI N.º0 427, DE 4 DE\nMARÇO 2022\nArt. 1º Texto.\n"
            "Lei nº 192/2011, citada neste artigo.\n"
            "LEI No 428 DE 4 DE MARÇO DE 2022\nArt. 1º Outro texto.\n"
            "AVISO DE LICITAÇÃO\nTexto de outro ato.",
        ]
        atos = doem.separar_atos(paginas, [{"caderno": "Lei", "titulo": "LEIS"}])
        self.assertEqual([doem._chave_epigrafe(doem._linha(a.texto.splitlines()[0]))[1]
                          for a in atos], [427, 428])
        self.assertIn("192/2011", atos[0].texto)
        self.assertNotIn("Outro texto", atos[0].texto)
        self.assertNotIn("outro ato", atos[1].texto)

    def test_lei_orcamentaria_omite_anexos_pelo_intervalo_real(self):
        paginas = [
            "LEI Nº 100 DE 20 DE DEZEMBRO DE 2022\n"
            "Estima a receita e fixa a despesa.\nArt. 1º Fica aprovado o orçamento.",
            "Art. 2º Esta Lei entra em vigor.\nANEXO I\nTabela da receita.",
            "Tabela da despesa.\nDECRETO Nº 12\nArt. 1º Texto do decreto.",
        ]
        ato, = doem.separar_atos(paginas, [{"caderno": "Lei", "titulo": "LOA"}])
        self.assertIn("Art. 2º", ato.texto)
        self.assertIn("[anexos omitidos — ver PDF original, p. 2-3]", ato.texto)
        self.assertNotIn("Tabela", ato.texto)

    def test_ocr_real_figura_titulo_generico_leis_agrupadas_e_citacao(self):
        edicoes = json.loads((FIXTURES / "doem_ocr_falhas_excertos.json").read_text(encoding="utf-8"))
        for edicao, titulo, numeros in [
            (edicoes[0], "REPUBLICAÇÃO DAS LEIS 395 E 396", [395, 396]),
            (edicoes[1], "REPUBLICAÇÃO DE LEI", [444]),
        ]:
            with self.subTest(edicao=edicao["edicao"]):
                paginas = [""] * max(map(int, edicao["paginas"]))
                paginas[1] = "ÍNDICE DO DIÁRIO\n" + titulo
                for numero, linhas in edicao["paginas"].items():
                    paginas[int(numero) - 1] = "\n".join(linhas)
                atos = doem.separar_atos(paginas, [{"caderno": "Lei", "titulo": titulo}])
                self.assertEqual([int(doem.detectar_metadados(a.texto)["numero"]) for a in atos], numeros)
                self.assertEqual([a.pagina_inicial for a in atos], list(map(int, edicao["paginas"])))
                if len(atos) == 2:
                    self.assertNotIn("396", atos[0].texto)
                else:
                    self.assertIn("Lei 246 de 03 de julho de 2013.", atos[0].texto)

    def test_reprocessa_arquivo_em_cache_e_preserva_duplicado_e_item_concluido(self):
        from hashlib import sha256

        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as console:
            raiz = Path(tmp)
            cache, saida = raiz / "cache", raiz / "extra"
            cache.mkdir()
            edicao = doem.parse_busca(html("pesquisar_p303"))[0]
            visualizador = html("previsualizar_o2NJmkVL")
            url_pdf = doem.extrair_url_pdf(visualizador)
            (cache / (sha256(edicao.url_previsualizar.encode()).hexdigest() + ".html")).write_text(
                visualizador, encoding="utf-8"
            )
            (cache / (sha256(url_pdf.encode()).hexdigest() + ".pdf")).write_bytes(pdf_com_texto([
                "ÍNDICE\nLEIS", "LEI Nº 395 DE 29 DE DEZEMBRO DE 2020\nArt. 1º Texto.",
                "LEI Nº 396 DE 29 DE DEZEMBRO DE 2020\nArt. 1º Texto.",
            ]))
            pasta = saida / "municipais/BA/barra-do-choca/leis-ordinarias/2020"
            pasta.mkdir(parents=True)
            duplicado = pasta / "leis-ordinarias-395-2020.md"
            duplicado.write_text("original", encoding="utf-8")
            esperado = {"caderno": "Lei", "titulo": "LEIS"}
            chave = json.dumps(esperado, sort_keys=True)
            concluido = {"caderno": "Lei", "titulo": "LEI Nº 399", "estado": "gravado",
                         "arquivo": "arquivo-que-ja-nao-existe.md"}
            outra = json.dumps({"caderno": "Lei", "titulo": concluido["titulo"]},
                              ensure_ascii=False, sort_keys=True)
            edicoes = {
                edicao.codigo: {"numero": 2080, "data": edicao.data, "atos": {
                    chave: {**esperado, "estado": "falha"}, outra: concluido,
                }},
                "Ausente": {"numero": 2081, "data": edicao.data,
                            "atos": {chave: {**esperado, "estado": "falha"}}},
            }
            manifesto = raiz / "manifesto.json"
            manifesto.write_text(json.dumps({"saidas": {str(saida.resolve()): {
                "edicoes": edicoes, "falhas_busca": {},
            }}}), encoding="utf-8")
            args = ["coletar-doem", "--saida", str(saida), "--cache", str(cache),
                    "--reprocessar-falhas", "--cadernos", "lei,lei complementar,lei ordinária"]
            with patch.object(doem.ClienteDOEM, "baixar", side_effect=AssertionError("rede")):
                self.assertEqual(cli.main(args), 1, console.getvalue())
                self.assertEqual(cli.main(args), 1, console.getvalue())
            self.assertEqual(duplicado.read_text(encoding="utf-8"), "original")
            self.assertTrue((pasta / "leis-ordinarias-396-2020.md").is_file())
            edicoes = next(iter(json.loads(manifesto.read_text(encoding="utf-8"))["saidas"].values()))["edicoes"]
            atos = edicoes[edicao.codigo]["atos"]
            self.assertEqual([item["estado"] for item in atos[chave]["resultados"]], ["duplicado", "gravado"])
            self.assertEqual(atos[outra], concluido)
            self.assertIn("ausente no cache", edicoes["Ausente"]["atos"][chave]["motivo"])
            self.assertIn("edições: 1, atos gravados: 0", console.getvalue())
