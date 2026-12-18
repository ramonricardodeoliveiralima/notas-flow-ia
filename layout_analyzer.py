
from typing import Any


class LayoutAnalyzerError(Exception):
    """Erro relacionado à análise do layout."""


class LayoutAnalyzer:
    """Organiza os elementos reconhecidos pelo OCR em estruturas visuais."""

    def __init__(
        self,
        vertical_tolerance: float = 0.5,
        block_gap_multiplier: float = 2.0,
    ) -> None:
        if vertical_tolerance < 0:
            raise ValueError("A tolerância vertical não pode ser negativa.")

        if block_gap_multiplier <= 0:
            raise ValueError("O multiplicador de blocos deve ser positivo.")

        self.vertical_tolerance = vertical_tolerance
        self.block_gap_multiplier = block_gap_multiplier

    def group_words_into_lines(
        self,
        words: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Agrupa palavras que pertencem à mesma linha visual."""

        if not words:
            return []

        ordered_words = sorted(
            words,
            key=lambda word: (
                word["top"] + word["height"] / 2,
                word["left"],
            ),
        )

        lines = []

        for word in ordered_words:
            word_center = word["top"] + word["height"] / 2
            word_height = max(word["height"], 1)

            matching_line = None
            smallest_distance = float("inf")

            for line in lines:
                line_center = line["center_y"]
                line_height = line["height"]

                reference_height = max(
                    (word_height + line_height) / 2,
                    1,
                )

                distance = abs(word_center - line_center)

                allowed_distance = (
                    reference_height * self.vertical_tolerance
                )

                if (
                    distance <= allowed_distance
                    and distance < smallest_distance
                ):
                    matching_line = line
                    smallest_distance = distance

            if matching_line is None:
                lines.append({
                    "words": [word],
                    "center_y": word_center,
                    "height": word_height,
                })
            else:
                matching_line["words"].append(word)

                matching_line["center_y"] = sum(
                    item["top"] + item["height"] / 2
                    for item in matching_line["words"]
                ) / len(matching_line["words"])

                matching_line["height"] = sum(
                    item["height"]
                    for item in matching_line["words"]
                ) / len(matching_line["words"])

        results = []

        for line in lines:
            line_words = sorted(
                line["words"],
                key=lambda word: word["left"],
            )

            left = min(word["left"] for word in line_words)
            top = min(word["top"] for word in line_words)

            right = max(
                word["left"] + word["width"]
                for word in line_words
            )

            bottom = max(
                word["top"] + word["height"]
                for word in line_words
            )

            results.append({
                "text": " ".join(
                    word["text"] for word in line_words
                ),
                "words": line_words,
                "left": left,
                "top": top,
                "width": right - left,
                "height": bottom - top,
                "confidence": sum(
                    word["confidence"] for word in line_words
                ) / len(line_words),
            })

        return sorted(results, key=lambda line: (line["top"], line["left"]))

    def group_lines_into_blocks(
        self,
        lines: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Agrupa linhas próximas verticalmente em blocos visuais."""

        if not lines:
            return []

        ordered_lines = sorted(
            lines,
            key=lambda line: (line["top"], line["left"]),
        )

        blocks = []
        current_block = [ordered_lines[0]]

        for line in ordered_lines[1:]:
            previous_line = current_block[-1]

            previous_bottom = (
                previous_line["top"] + previous_line["height"]
            )

            current_gap = line["top"] - previous_bottom

            reference_height = max(
                previous_line["height"],
                line["height"],
                1,
            )

            if current_gap <= (
                reference_height * self.block_gap_multiplier
            ):
                current_block.append(line)
            else:
                blocks.append(current_block)
                current_block = [line]

        blocks.append(current_block)

        results = []

        for block_number, block_lines in enumerate(blocks, start=1):
            left = min(line["left"] for line in block_lines)
            top = min(line["top"] for line in block_lines)

            right = max(
                line["left"] + line["width"]
                for line in block_lines
            )

            bottom = max(
                line["top"] + line["height"]
                for line in block_lines
            )

            results.append({
                "block_num": block_number,
                "text": "\n".join(
                    line["text"] for line in block_lines
                ),
                "lines": block_lines,
                "left": left,
                "top": top,
                "width": right - left,
                "height": bottom - top,
            })

        return results

    def analyze(
        self,
        words: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Executa o agrupamento completo dos elementos do OCR."""

        if not isinstance(words, list):
            raise TypeError("Os dados do OCR devem ser fornecidos em uma lista.")

        if not words:
            return {
                "total_words": 0,
                "total_lines": 0,
                "total_blocks": 0,
                "lines": [],
                "blocks": [],
            }

        required_fields = {
            "text",
            "confidence",
            "left",
            "top",
            "width",
            "height",
        }

        for index, word in enumerate(words):
            if not isinstance(word, dict):
                raise LayoutAnalyzerError(
                    f"Elemento OCR inválido na posição {index}."
                )

            missing_fields = required_fields - word.keys()

            if missing_fields:
                raise LayoutAnalyzerError(
                    f"Campos ausentes no elemento {index}: "
                    f"{', '.join(sorted(missing_fields))}"
                )

            if word["width"] < 0 or word["height"] < 0:
                raise LayoutAnalyzerError(
                    f"Dimensões inválidas no elemento {index}."
                )

        lines = self.group_words_into_lines(words)
        blocks = self.group_lines_into_blocks(lines)

        return {
            "total_words": len(words),
            "total_lines": len(lines),
            "total_blocks": len(blocks),
            "lines": lines,
            "blocks": blocks,
        }
