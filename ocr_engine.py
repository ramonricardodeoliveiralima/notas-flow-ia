
from pathlib import Path
from typing import Any

import pytesseract
from PIL import Image, ImageOps


# Caminho do executável do Tesseract no Windows.
TESSERACT_CMD = Path(
    r"C:\Program Files\Tesseract-OCR\tesseract.exe"
)


class OCREngineError(Exception):
    """Erro relacionado à execução do mecanismo de OCR."""


class OCREngine:
    """Executa OCR em imagens utilizando o Tesseract."""

    def __init__(
        self,
        languages: str = "por+eng",
        config: str = "--psm 3",
    ) -> None:
        self.languages = languages
        self.config = config

        if not TESSERACT_CMD.is_file():
            raise OCREngineError(
                f"Executável do Tesseract não encontrado: {TESSERACT_CMD}"
            )

        pytesseract.pytesseract.tesseract_cmd = str(TESSERACT_CMD)

    def _validate_image_path(self, image_path: str | Path) -> Path:
        """Valida a existência do arquivo de imagem."""

        path = Path(image_path)

        if not path.is_file():
            raise FileNotFoundError(
                f"Imagem não encontrada: {path}"
            )

        return path

    def extract_text(self, image_path: str | Path) -> str:
        """Extrai texto de uma imagem."""

        path = self._validate_image_path(image_path)

        try:
            with Image.open(path) as image:
                image.load()

                text = pytesseract.image_to_string(
                    image,
                    lang=self.languages,
                    config=self.config,
                )

            return text.strip()

        except pytesseract.TesseractNotFoundError as exc:
            raise OCREngineError(
                "Não foi possível executar o Tesseract."
            ) from exc

        except pytesseract.TesseractError as exc:
            raise OCREngineError(
                f"Falha durante o processamento OCR: {exc}"
            ) from exc

        except OSError as exc:
            raise OCREngineError(
                f"Não foi possível abrir ou processar a imagem: {exc}"
            ) from exc

    def extract_data(self, image_path: str | Path) -> list[dict[str, Any]]:
        """Extract words and retry weak scans with contrast and segmentation variants."""
        path = self._validate_image_path(image_path)
        try:
            with Image.open(path) as image:
                image.load()
                source = image.convert("RGB")
                best = self._extract_words(source, self.config)
                if self._needs_retry(best):
                    enhanced = ImageOps.autocontrast(ImageOps.grayscale(source))
                    candidates = [
                        (enhanced, "--psm 6"),
                        (enhanced.point(lambda value: 255 if value >= 170 else 0), "--psm 11"),
                    ]
                    best_score = self._quality_score(best)
                    for candidate_image, candidate_config in candidates:
                        candidate = self._extract_words(candidate_image, candidate_config)
                        candidate_score = self._quality_score(candidate)
                        if candidate_score > best_score:
                            best, best_score = candidate, candidate_score
                return best
        except pytesseract.TesseractNotFoundError as exc:
            raise OCREngineError("Tesseract executable was not found.") from exc
        except pytesseract.TesseractError as exc:
            raise OCREngineError(f"OCR processing failed: {exc}") from exc
        except OSError as exc:
            raise OCREngineError(f"Could not open or process the image: {exc}") from exc

    def _extract_words(self, image: Image.Image, config: str) -> list[dict[str, Any]]:
        ocr_data = pytesseract.image_to_data(
            image, lang=self.languages, config=config,
            output_type=pytesseract.Output.DICT,
        )
        results = []
        for index, raw_text in enumerate(ocr_data["text"]):
            word_text = str(raw_text).strip()
            if not word_text:
                continue
            try:
                confidence = float(ocr_data["conf"][index])
            except (ValueError, TypeError):
                confidence = -1.0
            results.append({
                "text": word_text, "confidence": confidence,
                "left": int(ocr_data["left"][index]),
                "top": int(ocr_data["top"][index]),
                "width": int(ocr_data["width"][index]),
                "height": int(ocr_data["height"][index]),
                "page_num": int(ocr_data["page_num"][index]),
                "block_num": int(ocr_data["block_num"][index]),
                "par_num": int(ocr_data["par_num"][index]),
                "line_num": int(ocr_data["line_num"][index]),
                "word_num": int(ocr_data["word_num"][index]),
            })
        return results

    @staticmethod
    def _quality_score(words: list[dict[str, Any]]) -> float:
        confidences = [float(word["confidence"]) for word in words
                       if 0 <= float(word.get("confidence", -1)) <= 100]
        if not confidences:
            return -1.0
        characters = sum(len(str(word.get("text", ""))) for word in words)
        return (sum(confidences) / len(confidences)
                + min(characters, 500) * 0.02
                + min(len(words), 100) * 0.05)

    @classmethod
    def _needs_retry(cls, words: list[dict[str, Any]]) -> bool:
        confidences = [float(word["confidence"]) for word in words
                       if 0 <= float(word.get("confidence", -1)) <= 100]
        characters = sum(len(str(word.get("text", ""))) for word in words)
        if not confidences:
            return True
        return (sum(confidences) / len(confidences) < 75
                or len(words) < 15 or characters < 80)

    def get_image_info(self, image_path: str | Path) -> dict[str, Any]:
        """Retorna informações básicas da imagem."""

        path = self._validate_image_path(image_path)

        try:
            with Image.open(path) as image:
                return {
                    "file_name": path.name,
                    "format": image.format,
                    "mode": image.mode,
                    "width": image.width,
                    "height": image.height,
                }

        except OSError as exc:
            raise OCREngineError(
                f"Não foi possível ler as informações da imagem: {exc}"
            ) from exc
