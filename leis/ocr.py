"""OCR de páginas digitalizadas com o motor pt-BR do Windows."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader


MIN_CARACTERES_UTEIS = 200


class OcrIndisponivel(RuntimeError):
    """O Windows ou o motor pt-BR não pôde ser usado."""


def precisa_ocr(texto: str) -> bool:
    return sum(c.isalnum() for c in texto) < MIN_CARACTERES_UTEIS


def motor_ocr():
    try:
        from PIL import Image
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    except (ImportError, OSError) as erro:
        raise OcrIndisponivel("precisa de OCR: Pillow ou Windows.Media.Ocr indisponível") from erro
    motor = OcrEngine.try_create_from_language(Language("pt-BR"))
    if motor is None:
        raise OcrIndisponivel("precisa de OCR: idioma pt-BR indisponível no Windows")
    return motor, OcrEngine.max_image_dimension


async def _reconhecer_imagem(motor, imagem, dimensao_maxima):
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    if max(imagem.size) > dimensao_maxima:
        imagem.thumbnail((dimensao_maxima, dimensao_maxima))
    with BytesIO() as png:
        imagem.save(png, format="PNG")
        dados = png.getvalue()
    with InMemoryRandomAccessStream() as fluxo:
        with DataWriter(fluxo) as escritor:
            escritor.write_bytes(dados)
            await escritor.store_async()
            escritor.detach_stream()
        fluxo.seek(0)
        decodificador = await BitmapDecoder.create_async(fluxo)
        with await decodificador.get_software_bitmap_async(
            BitmapPixelFormat.BGRA8, BitmapAlphaMode.IGNORE
        ) as bitmap:
            resultado = await motor.recognize_async(bitmap)
            return "\n".join(linha.text for linha in resultado.lines)


async def _reconhecer(caminho_pdf: Path, paginas: set[int] | None, forcar: bool) -> list[str]:
    with caminho_pdf.open("rb") as arquivo:
        leitor = PdfReader(arquivo)
        if paginas is not None and not all(1 <= n <= len(leitor.pages) for n in paginas):
            raise ValueError("Número de página fora do PDF (use numeração a partir de 1)")
        textos = [""] * len(leitor.pages)
        motor = None
        imagens_recorrentes = {}
        for numero, pagina in enumerate(leitor.pages, 1):
            if paginas is not None and numero not in paginas:
                continue
            nativo = pagina.extract_text()
            if (not forcar and not precisa_ocr(nativo)) or not pagina.images.keys():
                continue
            if motor is None:
                motor, dimensao = motor_ocr()
            existentes = {" ".join(linha.split()).casefold() for linha in nativo.splitlines()}
            linhas = []
            for imagem in pagina.images:
                referencia = imagem.indirect_reference
                chave = (referencia.idnum, referencia.generation) if referencia else None
                texto = imagens_recorrentes.get(chave)
                if texto is None:
                    with imagem.image.copy() as pixels:
                        texto = await _reconhecer_imagem(motor, pixels, dimensao)
                    if chave is not None:
                        imagens_recorrentes[chave] = texto
                linhas.extend(linha for linha in texto.splitlines()
                              if " ".join(linha.split()).casefold() not in existentes)
            textos[numero - 1] = "\n".join(linhas)
        return textos


def ocr_pdf(caminho_pdf: str | Path, paginas: Iterable[int] | None = None, *,
            forcar: bool = False) -> list[str]:
    """Retorna o OCR por página, com posições vazias para páginas puladas.

    `paginas` contém números de página a partir de 1. Por padrão, examina todo o PDF.
    Com `forcar`, considera imagens de páginas com texto nativo acima do limite.
    """
    try:
        return asyncio.run(_reconhecer(Path(caminho_pdf), None if paginas is None else set(paginas), forcar))
    except OcrIndisponivel:
        raise
    except (OSError, RuntimeError) as erro:
        raise OcrIndisponivel(f"precisa de OCR: {erro}") from erro
