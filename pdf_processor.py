"""Leitura hibrida de PDFs e persistencia de evidencias no SQLite.

Esta etapa faz somente a leitura por pagina e o registro da evidencia original.
A interpretacao comercial (fornecedor, produtos, precos e condicoes) sera
implementada em uma camada posterior, sem alterar o texto extraido.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

try:
    import fitz  # PyMuPDF
except ImportError as exc:  # pragma: no cover - depende do ambiente instalado
    raise ImportError(
        "A dependencia PyMuPDF nao esta instalada. Instale com: pip install pymupdf"
    ) from exc

from database.connection import DEFAULT_DATABASE_PATH, database_connection
from layout_analyzer import LayoutAnalyzer


LOGGER = logging.getLogger(__name__)
PROCESSOR_VERSION = "pdf_processor-1.0.0"
DEFAULT_OCR_DPI = 300
DEFAULT_MIN_NATIVE_TEXT_CHARS = 20


class PDFProcessingError(RuntimeError):
    """Erro de validacao ou processamento de um recebimento PDF."""


@dataclass(frozen=True)
class DuplicateFile:
    """Identifica uma duplicidade encontrada antes de criar o recebimento."""

    incoming_path: str
    existing_archive_id: int | None
    existing_receipt_code: str | None
    existing_path: str


class DuplicatePDFError(PDFProcessingError):
    """Sinaliza PDFs repetidos; o usuario pode confirmar novo processamento."""

    def __init__(self, duplicates: Iterable[DuplicateFile]) -> None:
        self.duplicates = tuple(duplicates)
        details = "; ".join(
            f"{Path(item.incoming_path).name} ja consta em {item.existing_path}"
            for item in self.duplicates
        )
        super().__init__(
            "Foram encontrados PDFs com conteudo ja recebido. "
            "Revise a duplicidade ou confirme o processamento com allow_duplicates=True. "
            + details
        )


@dataclass(frozen=True)
class ProcessedFileResult:
    arquivo_id: int
    caminho: str
    quantidade_paginas: int
    paginas_texto_nativo: int
    paginas_ocr: int
    paginas_sem_conteudo: int
    paginas_com_falha: int
    caracteres_extraidos: int
    status: str
    erro: str | None = None


@dataclass(frozen=True)
class ReceiptProcessingResult:
    documento_id: int
    codigo_pf: str
    execucao_id: int
    status: str
    arquivos: tuple[ProcessedFileResult, ...]

    @property
    def quantidade_arquivos(self) -> int:
        return len(self.arquivos)

    @property
    def quantidade_paginas(self) -> int:
        return sum(item.quantidade_paginas for item in self.arquivos)

    @property
    def caracteres_extraidos(self) -> int:
        return sum(item.caracteres_extraidos for item in self.arquivos)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["quantidade_arquivos"] = self.quantidade_arquivos
        data["quantidade_paginas"] = self.quantidade_paginas
        data["caracteres_extraidos"] = self.caracteres_extraidos
        return data


@dataclass(frozen=True)
class _PreparedPDF:
    path: Path
    sha256: str
    page_count: int


@dataclass(frozen=True)
class _PageExtraction:
    text: str
    method: str | None
    content_type: str | None
    coordinates: str | None
    confidence: float | None
    status: str
    alert: str | None = None


class PDFProcessor:
    """Processa um ou varios PDFs como um unico recebimento PF.

    - Prioriza texto nativo do PDF.
    - Usa OCR somente quando a pagina nao tem texto nativo suficiente e
      contem imagem digitalizada.
    - Preserva texto, pagina, metodo, coordenadas e confianca como evidencia.
    - Nao interpreta fornecedor, produto, preco ou regra comercial nesta etapa.
    """

    def __init__(
        self,
        database_path: str | Path | None = None,
        *,
        ocr_engine: Any | None = None,
        layout_analyzer: LayoutAnalyzer | None = None,
        ocr_dpi: int = DEFAULT_OCR_DPI,
        min_native_text_chars: int = DEFAULT_MIN_NATIVE_TEXT_CHARS,
    ) -> None:
        if ocr_dpi < 72:
            raise ValueError("ocr_dpi deve ser igual ou superior a 72")
        if min_native_text_chars < 1:
            raise ValueError("min_native_text_chars deve ser maior que zero")

        self.database_path = Path(database_path).resolve() if database_path else DEFAULT_DATABASE_PATH
        self._ocr_engine = ocr_engine
        self.layout_analyzer = layout_analyzer or LayoutAnalyzer()
        self.ocr_dpi = ocr_dpi
        self.min_native_text_chars = min_native_text_chars

    def process_files(
        self,
        pdf_paths: Iterable[str | Path],
        *,
        allow_duplicates: bool = False,
        received_at: datetime | str | None = None,
    ) -> ReceiptProcessingResult:
        """Processa PDFs em um recebimento e retorna seus identificadores.

        Duplicidades sao detectadas antes da gravacao. Por padrao, o metodo
        interrompe o envio; allow_duplicates=True representa a confirmacao
        explicita do usuario para registrar um novo recebimento.
        """
        prepared = self._prepare_pdfs(pdf_paths)
        if not prepared:
            raise ValueError("Informe pelo menos um arquivo PDF")

        if not self.database_path.is_file():
            raise PDFProcessingError(
                f"Banco SQLite nao encontrado: {self.database_path}. "
                "Inicialize o banco antes de processar PDFs."
            )

        duplicates = self._find_duplicates(prepared)
        if duplicates and not allow_duplicates:
            raise DuplicatePDFError(duplicates)

        received_datetime = self._normalize_datetime(received_at)
        received_iso = received_datetime.isoformat(timespec="seconds")

        documento_id, codigo_pf, execucao_id, file_ids = self._create_receipt(
            prepared,
            received_iso,
        )

        file_results: list[ProcessedFileResult] = []
        for pdf, arquivo_id in zip(prepared, file_ids):
            result = self._process_one_file(
                pdf,
                arquivo_id=arquivo_id,
                execucao_id=execucao_id,
            )
            file_results.append(result)

        failed_files = sum(item.status == "falha_leitura" for item in file_results)
        succeeded_files = len(file_results) - failed_files
        if failed_files == 0:
            final_status = "concluido"
            execution_status = "concluida"
        elif succeeded_files == 0:
            final_status = "erro"
            execution_status = "erro"
        else:
            final_status = "concluido_com_pendencias"
            execution_status = "concluida_com_pendencias"

        finished_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        with database_connection(self.database_path) as connection:
            connection.execute(
                "UPDATE documentos SET status_processamento = ? WHERE documento_id = ?",
                (final_status, documento_id),
            )
            connection.execute(
                """UPDATE execucoes_processamento
                   SET status_execucao = ?, data_fim = ?
                   WHERE execucao_id = ?""",
                (execution_status, finished_iso, execucao_id),
            )

        return ReceiptProcessingResult(
            documento_id=documento_id,
            codigo_pf=codigo_pf,
            execucao_id=execucao_id,
            status=final_status,
            arquivos=tuple(file_results),
        )

    def _prepare_pdfs(self, pdf_paths: Iterable[str | Path]) -> list[_PreparedPDF]:
        prepared: list[_PreparedPDF] = []
        for item in pdf_paths:
            path = Path(item).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Arquivo nao encontrado: {path}")
            if path.suffix.lower() != ".pdf":
                raise PDFProcessingError(f"O arquivo nao possui extensao PDF: {path.name}")

            try:
                pdf = fitz.open(path)
                try:
                    if pdf.needs_pass:
                        raise PDFProcessingError(
                            f"O PDF esta protegido por senha e nao pode ser lido: {path.name}"
                        )
                    page_count = pdf.page_count
                finally:
                    pdf.close()
            except PDFProcessingError:
                raise
            except Exception as exc:
                raise PDFProcessingError(
                    f"Nao foi possivel abrir o PDF {path.name}: {exc}"
                ) from exc

            if page_count <= 0:
                raise PDFProcessingError(f"O PDF nao possui paginas: {path.name}")

            prepared.append(
                _PreparedPDF(path=path, sha256=self._sha256(path), page_count=page_count)
            )
        return prepared

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _find_duplicates(self, prepared: list[_PreparedPDF]) -> list[DuplicateFile]:
        duplicates: list[DuplicateFile] = []
        seen_in_batch: dict[str, Path] = {}

        with database_connection(self.database_path) as connection:
            for pdf in prepared:
                previous_batch_path = seen_in_batch.get(pdf.sha256)
                if previous_batch_path is not None:
                    duplicates.append(
                        DuplicateFile(
                            incoming_path=str(pdf.path),
                            existing_archive_id=None,
                            existing_receipt_code=None,
                            existing_path=str(previous_batch_path),
                        )
                    )
                    continue

                seen_in_batch[pdf.sha256] = pdf.path
                row = connection.execute(
                    """SELECT a.arquivo_id, a.caminho_arquivo, d.codigo_pf
                       FROM arquivos_documento a
                       JOIN documentos d ON d.documento_id = a.documento_id
                       WHERE a.hash_sha256 = ?
                       ORDER BY a.arquivo_id
                       LIMIT 1""",
                    (pdf.sha256,),
                ).fetchone()
                if row:
                    duplicates.append(
                        DuplicateFile(
                            incoming_path=str(pdf.path),
                            existing_archive_id=int(row["arquivo_id"]),
                            existing_receipt_code=str(row["codigo_pf"]),
                            existing_path=str(row["caminho_arquivo"]),
                        )
                    )
        return duplicates

    @staticmethod
    def _normalize_datetime(value: datetime | str | None) -> datetime:
        if value is None:
            return datetime.now().astimezone()
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError as exc:
                raise ValueError(
                    "received_at deve ser uma data ISO 8601 ou um objeto datetime"
                ) from exc
        if not isinstance(value, datetime):
            raise TypeError("received_at deve ser datetime, texto ISO 8601 ou None")
        if value.tzinfo is None:
            return value.astimezone()
        return value.astimezone()

    @staticmethod
    def _next_receipt_code(connection: Any, received_datetime: datetime) -> str:
        prefix = f"PF-{received_datetime:%Y%m%d}-"
        rows = connection.execute(
            "SELECT codigo_pf FROM documentos WHERE codigo_pf LIKE ?",
            (f"{prefix}%",),
        ).fetchall()
        highest = 0
        for row in rows:
            try:
                highest = max(highest, int(str(row["codigo_pf"]).rsplit("-", 1)[1]))
            except (IndexError, ValueError):
                continue
        return f"{prefix}{highest + 1:06d}"

    def _create_receipt(
        self,
        prepared: list[_PreparedPDF],
        received_iso: str,
    ) -> tuple[int, str, int, list[int]]:
        received_datetime = datetime.fromisoformat(received_iso)
        created_iso = datetime.now().astimezone().isoformat(timespec="seconds")

        with database_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            codigo_pf = self._next_receipt_code(connection, received_datetime)
            cursor = connection.execute(
                """INSERT INTO documentos
                   (codigo_pf, data_recebimento, status_processamento, status_documento, data_criacao)
                   VALUES (?, ?, 'processando', 'ativo', ?)""",
                (codigo_pf, received_iso, created_iso),
            )
            documento_id = int(cursor.lastrowid)

            cursor = connection.execute(
                """INSERT INTO execucoes_processamento
                   (documento_id, numero_execucao, versao_motor, status_execucao, data_inicio)
                   VALUES (?, 1, ?, 'processando', ?)""",
                (documento_id, PROCESSOR_VERSION, created_iso),
            )
            execucao_id = int(cursor.lastrowid)

            file_ids: list[int] = []
            for pdf in prepared:
                cursor = connection.execute(
                    """INSERT INTO arquivos_documento
                       (documento_id, nome_original, caminho_arquivo, hash_sha256,
                        quantidade_paginas, status_processamento, status_arquivo, data_recebimento)
                       VALUES (?, ?, ?, ?, ?, 'aguardando_leitura', 'ativo', ?)""",
                    (
                        documento_id,
                        pdf.path.name,
                        str(pdf.path),
                        pdf.sha256,
                        pdf.page_count,
                        received_iso,
                    ),
                )
                file_ids.append(int(cursor.lastrowid))

        return documento_id, codigo_pf, execucao_id, file_ids

    def _get_ocr_engine(self) -> Any:
        if self._ocr_engine is None:
            try:
                from ocr_engine import OCREngine

                self._ocr_engine = OCREngine()
            except Exception as exc:
                raise PDFProcessingError(f"Nao foi possivel inicializar o OCR: {exc}") from exc
        return self._ocr_engine

    def _process_one_file(
        self,
        pdf: _PreparedPDF,
        *,
        arquivo_id: int,
        execucao_id: int,
    ) -> ProcessedFileResult:
        with database_connection(self.database_path) as connection:
            connection.execute(
                "UPDATE arquivos_documento SET status_processamento = 'extraindo_texto' WHERE arquivo_id = ?",
                (arquivo_id,),
            )

        native_pages = 0
        ocr_pages = 0
        empty_pages = 0
        failed_pages = 0
        character_count = 0
        file_error: str | None = None

        try:
            document = fitz.open(pdf.path)
            try:
                for page_index in range(document.page_count):
                    page = document.load_page(page_index)
                    page_number = page_index + 1
                    native_text = page.get_text("text", sort=True).strip()
                    page_images = page.get_images(full=True)
                    has_images = bool(page_images)
                    image_coverage = self._image_coverage(page, page_images) if has_images else 0.0
                    content_type = self._classify_page(native_text, has_images)

                    extraction: _PageExtraction
                    should_use_ocr = (
                        (has_images and (
                            len(native_text) < self.min_native_text_chars
                            or (image_coverage >= 0.35 and len(native_text) < 140)
                        ))
                        or (not native_text and not has_images and self._has_vector_content(page))
                    )

                    if should_use_ocr:
                        with database_connection(self.database_path) as connection:
                            connection.execute(
                                "UPDATE arquivos_documento SET status_processamento = 'executando_ocr' WHERE arquivo_id = ?",
                                (arquivo_id,),
                            )
                        try:
                            extraction = self._extract_with_ocr(page, native_text, content_type)
                        except Exception as exc:  # registra falha de ferramenta sem perder o recebimento
                            LOGGER.exception("Falha de OCR em %s, pagina %s", pdf.path.name, page_number)
                            extraction = _PageExtraction(
                                text="",
                                method="ocr",
                                content_type=content_type,
                                coordinates=None,
                                confidence=None,
                                status="falha",
                                alert=f"Falha ao executar OCR: {exc}",
                            )
                    elif native_text:
                        extraction = self._extract_native(page, native_text, content_type)
                    else:
                        extraction = _PageExtraction(
                            text="",
                            method=None,
                            content_type=content_type,
                            coordinates=None,
                            confidence=None,
                            status="sem_conteudo",
                        )

                    page_id = self._save_page_and_evidence(
                        arquivo_id=arquivo_id,
                        page_number=page_number,
                        execution_id=execucao_id,
                        extraction=extraction,
                    )
                    del page_id  # a etapa 3.2 vinculara interpretacoes a esta evidencia

                    character_count += len(extraction.text)
                    if extraction.method == "texto_nativo":
                        native_pages += 1
                    elif extraction.method == "ocr":
                        ocr_pages += 1
                    if extraction.status == "sem_conteudo":
                        empty_pages += 1
                    elif extraction.status == "falha":
                        failed_pages += 1
                        file_error = file_error or extraction.alert or "Falha de leitura em uma pagina"
            finally:
                document.close()
        except Exception as exc:
            LOGGER.exception("Falha ao processar o arquivo %s", pdf.path.name)
            failed_pages += 1
            file_error = str(exc)

        file_status = "falha_leitura" if failed_pages else "extraido"
        with database_connection(self.database_path) as connection:
            connection.execute(
                "UPDATE arquivos_documento SET status_processamento = ? WHERE arquivo_id = ?",
                (file_status, arquivo_id),
            )

        return ProcessedFileResult(
            arquivo_id=arquivo_id,
            caminho=str(pdf.path),
            quantidade_paginas=pdf.page_count,
            paginas_texto_nativo=native_pages,
            paginas_ocr=ocr_pages,
            paginas_sem_conteudo=empty_pages,
            paginas_com_falha=failed_pages,
            caracteres_extraidos=character_count,
            status=file_status,
            erro=file_error,
        )

    @staticmethod
    def _classify_page(native_text: str, has_images: bool) -> str | None:
        if native_text and has_images:
            return "misto"
        if native_text:
            return "texto"
        if has_images:
            return "imagem"
        return None

    @staticmethod
    def _image_coverage(page: Any, images: list[tuple]) -> float:
        """Estimate visible raster coverage so mixed scan pages also use OCR."""
        try:
            page_area = float(page.rect.width) * float(page.rect.height)
            if page_area <= 0:
                return 0.0
            covered_area = 0.0
            for image in images:
                xref = int(image[0])
                for rectangle in page.get_image_rects(xref):
                    clipped = rectangle & page.rect
                    if not clipped.is_empty:
                        covered_area += float(clipped.width) * float(clipped.height)
            return min(1.0, covered_area / page_area)
        except (AttributeError, IndexError, TypeError, ValueError):
            return 0.0

    @staticmethod
    def _has_vector_content(page: Any) -> bool:
        """Detect scanned pages stored as many vector paths rather than images."""
        try:
            return len(page.get_drawings()) >= 20
        except (AttributeError, TypeError):
            return False

    @staticmethod
    def _extract_native(page: Any, text: str, content_type: str | None) -> _PageExtraction:
        blocks: list[dict[str, Any]] = []
        for block in page.get_text("blocks", sort=True):
            if len(block) < 7 or int(block[6]) != 0:
                continue
            block_text = str(block[4]).strip()
            if not block_text:
                continue
            blocks.append({
                "text": block_text,
                "bbox": [round(float(value), 3) for value in block[:4]],
            })

        coordinates = json.dumps(
            {
                "coordinate_system": "pdf_points",
                "page_size": [round(float(page.rect.width), 3), round(float(page.rect.height), 3)],
                "blocks": blocks,
            },
            ensure_ascii=False,
        )
        return _PageExtraction(
            text=text,
            method="texto_nativo",
            content_type=content_type,
            coordinates=coordinates,
            confidence=None,
            status="extraido",
        )

    def _extract_with_ocr(
        self,
        page: Any,
        native_text: str,
        content_type: str | None,
    ) -> _PageExtraction:
        pixmap = page.get_pixmap(dpi=self.ocr_dpi, alpha=False)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temporary:
            temporary_path = Path(temporary.name)
        try:
            pixmap.save(temporary_path)
            words = self._get_ocr_engine().extract_data(temporary_path)
        finally:
            temporary_path.unlink(missing_ok=True)

        analysis = self.layout_analyzer.analyze(words)
        lines = analysis["lines"]
        text = "\n".join(line["text"] for line in lines).strip()

        valid_confidences = [
            float(word["confidence"])
            for word in words
            if 0 <= float(word.get("confidence", -1)) <= 100
        ]
        confidence = (
            sum(valid_confidences) / len(valid_confidences)
            if valid_confidences
            else None
        )

        scale = 72.0 / self.ocr_dpi
        coordinate_data = {
            "coordinate_system": "render_pixels",
            "page_size_points": [round(float(page.rect.width), 3), round(float(page.rect.height), 3)],
            "render_dpi": self.ocr_dpi,
            "points_per_pixel": round(scale, 8),
            "native_text_omitted_from_ocr": bool(native_text),
            "words": [
                {
                    "text": word["text"],
                    "confidence": word["confidence"],
                    "bbox_pixels": [word["left"], word["top"], word["width"], word["height"]],
                }
                for word in words
            ],
            "lines": [
                {
                    "text": line["text"],
                    "bbox_pixels": [line["left"], line["top"], line["width"], line["height"]],
                }
                for line in lines
            ],
        }
        coordinates = json.dumps(coordinate_data, ensure_ascii=False)
        if not text:
            return _PageExtraction(
                text="",
                method="ocr",
                content_type=content_type,
                coordinates=coordinates,
                confidence=confidence,
                status="falha",
                alert="O OCR nao reconheceu texto nesta pagina. A pagina precisa de revisao.",
            )

        return _PageExtraction(
            text=text,
            method="ocr",
            content_type=content_type,
            coordinates=coordinates,
            confidence=confidence,
            status="extraido",
        )

    def _save_page_and_evidence(
        self,
        *,
        arquivo_id: int,
        page_number: int,
        execution_id: int,
        extraction: _PageExtraction,
    ) -> int:
        extracted_at = datetime.now().astimezone().isoformat(timespec="seconds")
        with database_connection(self.database_path) as connection:
            cursor = connection.execute(
                """INSERT INTO paginas_documento
                   (arquivo_id, numero_pagina, tipo_conteudo, status_extracao)
                   VALUES (?, ?, ?, ?)""",
                (arquivo_id, page_number, extraction.content_type, extraction.status),
            )
            page_id = int(cursor.lastrowid)

            if extraction.method is not None:
                cursor = connection.execute(
                    """INSERT INTO evidencias_extracao
                       (pagina_id, execucao_id, texto_original, coordenadas,
                        confianca_ocr, metodo_extracao, data_extracao)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        page_id,
                        execution_id,
                        extraction.text,
                        extraction.coordinates,
                        extraction.confidence,
                        extraction.method,
                        extracted_at,
                    ),
                )
                evidence_id = int(cursor.lastrowid)
                if extraction.alert:
                    connection.execute(
                        """INSERT INTO alertas_extracao
                           (evidencia_id, tipo_alerta, descricao, status_alerta, data_criacao)
                           VALUES (?, 'falha_ocr', ?, 'aberto', ?)""",
                        (evidence_id, extraction.alert, extracted_at),
                    )
            return page_id


def process_receipt(
    pdf_paths: Iterable[str | Path],
    *,
    database_path: str | Path | None = None,
    allow_duplicates: bool = False,
    received_at: datetime | str | None = None,
    ocr_engine: Any | None = None,
) -> ReceiptProcessingResult:
    """Atalho funcional para processar um recebimento sem instanciar a classe."""
    processor = PDFProcessor(database_path=database_path, ocr_engine=ocr_engine)
    return processor.process_files(
        pdf_paths,
        allow_duplicates=allow_duplicates,
        received_at=received_at,
    )
