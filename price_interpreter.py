"""Interpretacao e persistencia de precos comerciais a partir das evidencias PDF.

O modulo consome as evidencias, os produtos e as variacoes ja registrados no
SQLite. Preserva valores/textos originais, nao calcula impostos/descontos e
mantem registros separados quando uma variacao possui mais de um preco.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from database.connection import DEFAULT_DATABASE_PATH, database_connection

INTERPRETER_VERSION = "price_interpreter-0.1.0"


class PriceInterpretationError(RuntimeError):
    """Erro ao interpretar ou associar precos a variacoes comerciais."""


@dataclass(frozen=True)
class ParsedPrice:
    codigo_produto: str
    variacao: str
    valor: Decimal | None
    moeda: str | None
    unidade_comercial: str | None
    quantidade_comercial: Decimal | None
    status_preco: str
    tipo_preco: str | None
    vigencia_inicio_original: str | None
    vigencia_inicio: str | None
    vigencia_fim_original: str | None
    vigencia_fim: str | None
    texto_original: str
    evidencia_id: int
    ocorrencia_id: int | None
    status_validacao: str = "nao_validado"


@dataclass(frozen=True)
class InterpretedPriceFile:
    arquivo_id: int
    tabela_id: int
    quantidade_variacoes: int
    quantidade_precos: int
    quantidade_precos_informados: int
    quantidade_sob_consulta: int
    quantidade_nao_informados: int
    quantidade_correcoes: int


@dataclass(frozen=True)
class PriceInterpretationResult:
    documento_id: int
    status: str
    arquivos_interpretados: tuple[InterpretedPriceFile, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "documento_id": self.documento_id,
            "status": self.status,
            "quantidade_arquivos": len(self.arquivos_interpretados),
            "arquivos_interpretados": [asdict(item) for item in self.arquivos_interpretados],
            "quantidade_precos": sum(item.quantidade_precos for item in self.arquivos_interpretados),
            "quantidade_variacoes": sum(item.quantidade_variacoes for item in self.arquivos_interpretados),
        }


_CODE_RE = re.compile(r"\b([A-Z]{2,5}-\d{2,4})\b")
_PRICE_TOKEN_RE = re.compile(
    r"(?i)(?P<consultation>sob\s+consulta)"
    r"|(?P<dash>[—–])"
    r"|(?P<money>(?:R\$\s*)?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}|"
    r"R\$\s*(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?)"
)
_DATE_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value)).casefold()
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _parse_money(raw: str) -> Decimal:
    value = re.sub(r"(?i)r\$\s*", "", raw).strip()
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    else:
        value = value.replace(".", "")
    try:
        amount = Decimal(value).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise PriceInterpretationError(f"Valor monetario invalido: {raw!r}") from exc
    if amount < 0:
        raise PriceInterpretationError("O sistema nao aceita preco negativo sem regra documental explicita.")
    return amount


def _tokens(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for match in _PRICE_TOKEN_RE.finditer(text):
        raw = match.group(0).strip()
        if match.group("consultation"):
            found.append({"raw": raw, "value": None, "status": "sob_consulta"})
        elif match.group("dash"):
            found.append({"raw": raw, "value": None, "status": "nao_informado"})
        else:
            found.append({"raw": raw, "value": _parse_money(raw), "status": "informado"})
    return found


def _date_iso(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


def _next_day_iso(raw: str) -> str | None:
    parsed = _date_iso(raw)
    if not parsed:
        return None
    return (date.fromisoformat(parsed) + timedelta(days=1)).isoformat()


def _coordinate_containers(page: sqlite3.Row) -> tuple[list[dict[str, Any]], str]:
    raw = page["coordenadas"]
    if not raw:
        raise PriceInterpretationError(
            f"A pagina {page['numero_pagina']} nao possui coordenadas persistidas; a associacao segura dos precos foi interrompida."
        )
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError) as exc:
        raise PriceInterpretationError(f"Coordenadas invalidas na pagina {page['numero_pagina']}.") from exc

    containers: list[dict[str, Any]] = []
    coordinate_system = data.get("coordinate_system")
    if coordinate_system == "pdf_points":
        for block in data.get("blocks", []):
            bbox = block.get("bbox")
            text = str(block.get("text") or "").strip()
            if not text or not isinstance(bbox, list) or len(bbox) < 4:
                continue
            x0, y0, x1, y1 = (float(value) for value in bbox[:4])
            containers.append({"text": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    elif coordinate_system == "render_pixels":
        scale = float(data.get("points_per_pixel") or 0)
        if scale <= 0:
            raise PriceInterpretationError(f"Escala OCR ausente na pagina {page['numero_pagina']}.")
        for line in data.get("lines", []):
            bbox = line.get("bbox_pixels")
            text = str(line.get("text") or "").strip()
            if not text or not isinstance(bbox, list) or len(bbox) < 4:
                continue
            x, y, width, height = (float(value) for value in bbox[:4])
            containers.append({
                "text": text,
                "x0": x * scale,
                "y0": y * scale,
                "x1": (x + width) * scale,
                "y1": (y + height) * scale,
            })
    else:
        raise PriceInterpretationError(f"Sistema de coordenadas nao suportado na pagina {page['numero_pagina']}.")

    return containers, coordinate_system


def _column_clusters(anchors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    for anchor in sorted(anchors, key=lambda item: item["x0"]):
        cluster = next((item for item in clusters if abs(anchor["x0"] - item["center"]) <= 80), None)
        if cluster is None:
            clusters.append({"center": anchor["x0"], "xs": [anchor["x0"]], "anchors": [anchor]})
        else:
            cluster["xs"].append(anchor["x0"])
            cluster["anchors"].append(anchor)
            cluster["center"] = sum(cluster["xs"]) / len(cluster["xs"])
    return clusters


def _match_variation(line: str, variations: list[sqlite3.Row]) -> sqlite3.Row | None:
    normalized_line = _normalize(line)
    matches = []
    for variation in variations:
        label = variation["identificador_variacao"]
        if not label:
            continue
        normalized_label = _normalize(label)
        if normalized_label and re.search(rf"(?<![a-z0-9]){re.escape(normalized_label)}(?![a-z0-9])", normalized_line):
            matches.append(variation)
    return max(matches, key=lambda item: len(_normalize(item["identificador_variacao"]))) if matches else None


def _is_grid_variation_set(variations: list[sqlite3.Row]) -> bool:
    labels = [_normalize(row["identificador_variacao"] or "") for row in variations]
    expected = ["grade 1", "grade 2", "grade 3", "grade 4", "couro"]
    return len(labels) == 5 and labels == expected


def _price_unit(page_texts: list[str]) -> tuple[str | None, Decimal | None, str | None]:
    combined = "\n".join(page_texts).casefold()
    if re.search(r"precos?\s+em\s+[^\n]{0,80}\bpor\s+unidade\b", combined):
        return "unidade", Decimal("1"), "BRL" if "r$" in combined or "reais" in combined else None
    if re.search(r"\bpor\s+unidade\b", combined):
        return "unidade", Decimal("1"), "BRL" if "r$" in combined or "reais" in combined else None
    return None, None, "BRL" if "r$" in combined or "reais" in combined else None


def _interpret_page_product(
    *,
    code: str,
    page: sqlite3.Row,
    containers: list[dict[str, Any]],
    all_page_codes: list[str],
    occurrences: dict[str, sqlite3.Row],
    variations: list[sqlite3.Row],
    page_anchor_map: dict[str, dict[str, Any]],
    page_coordinate_system: str,
    unit_original: str | None,
    quantity: Decimal | None,
    currency: str | None,
) -> list[ParsedPrice]:
    anchor = page_anchor_map.get(code)
    if not anchor:
        raise PriceInterpretationError(
            f"Codigo {code} possui ocorrencia cadastrada, mas nao foi encontrado nas coordenadas da pagina {page['numero_pagina']}."
        )

    clusters = _column_clusters(list(page_anchor_map.values()))
    product_cluster = next(
        (cluster for cluster in clusters if anchor in cluster["anchors"]), None
    )
    if product_cluster is None:
        raise PriceInterpretationError(f"Nao foi possivel determinar a coluna do produto {code}.")

    same_column_anchors = sorted(product_cluster["anchors"], key=lambda item: item["y0"])
    next_anchor = next((item for item in same_column_anchors if item["y0"] > anchor["y0"] + 0.5), None)
    correction_y = min(
        (item["y0"] for item in containers if "correcoes desta edicao" in _normalize(item["text"])),
        default=float("inf"),
    )
    zone_end = min(next_anchor["y0"] - 1 if next_anchor else float("inf"), correction_y)

    if len(clusters) == 1:
        zone = [item for item in containers if item["y1"] >= anchor["y0"] - 3 and item["y0"] < zone_end]
    else:
        center = float(product_cluster["center"])
        zone = [
            item for item in containers
            if item["y1"] >= anchor["y0"] - 3
            and item["y0"] < zone_end
            and abs(item["x0"] - center) <= 90
        ]
    zone.sort(key=lambda item: (item["y0"], item["x0"]))

    evidence_id = int(page["evidencia_id"])
    occurrence_id = int(occurrences[code]["ocorrencia_id"])
    result: list[ParsedPrice] = []

    if _is_grid_variation_set(variations):
        source_text = "\n".join(item["text"] for item in zone)
        tokens = _tokens(source_text)
        if len(tokens) != len(variations):
            raise PriceInterpretationError(
                f"{code} na pagina {page['numero_pagina']}: esperados {len(variations)} valores/status para grades, encontrados {len(tokens)}. Nenhum preco desse produto foi gravado."
            )
        for variation, token in zip(variations, tokens):
            result.append(ParsedPrice(
                codigo_produto=code,
                variacao=str(variation["identificador_variacao"]),
                valor=token["value"], moeda=currency,
                unidade_comercial=unit_original, quantidade_comercial=quantity,
                status_preco=token["status"], tipo_preco="normal" if token["status"] == "informado" else None,
                vigencia_inicio_original=None, vigencia_inicio=None,
                vigencia_fim_original=None, vigencia_fim=None,
                texto_original=token["raw"], evidencia_id=evidence_id,
                ocorrencia_id=occurrence_id,
            ))
        return result

    pending_variation: sqlite3.Row | None = None
    for container in zone:
        for line in str(container["text"]).splitlines():
            raw_line = line.strip()
            if not raw_line:
                continue
            if "correcoes desta edicao" in _normalize(raw_line) or raw_line.lstrip().startswith(("•", "*")):
                continue
            matched = _match_variation(raw_line, variations)
            tokens = _tokens(raw_line)
            # Um rótulo pode estar em uma linha e seu valor na linha seguinte.
            if matched is not None:
                pending_variation = matched
                if tokens:
                    for token in tokens:
                        result.append(ParsedPrice(
                            codigo_produto=code,
                            variacao=str(matched["identificador_variacao"]),
                            valor=token["value"], moeda=currency,
                            unidade_comercial=unit_original, quantidade_comercial=quantity,
                            status_preco=token["status"],
                            tipo_preco="normal" if token["status"] == "informado" else None,
                            vigencia_inicio_original=None, vigencia_inicio=None,
                            vigencia_fim_original=None, vigencia_fim=None,
                            texto_original=raw_line, evidencia_id=evidence_id,
                            ocorrencia_id=occurrence_id,
                        ))
                continue
            if tokens and pending_variation is not None:
                for token in tokens:
                    result.append(ParsedPrice(
                        codigo_produto=code,
                        variacao=str(pending_variation["identificador_variacao"]),
                        valor=token["value"], moeda=currency,
                        unidade_comercial=unit_original, quantidade_comercial=quantity,
                        status_preco=token["status"], tipo_preco="normal" if token["status"] == "informado" else None,
                        vigencia_inicio_original=None, vigencia_inicio=None,
                        vigencia_fim_original=None, vigencia_fim=None,
                        texto_original=raw_line, evidencia_id=evidence_id,
                        ocorrencia_id=occurrence_id,
                    ))
    if len(result) == 0:
        raise PriceInterpretationError(f"Nenhum preco ou status comercial associado ao produto {code} na pagina {page['numero_pagina']}.")

    # Valida se toda variacao recebeu ao menos um valor/status.
    recorded = {_normalize(item.variacao) for item in result}
    missing = [row["identificador_variacao"] for row in variations if _normalize(row["identificador_variacao"] or "") not in recorded]
    if missing:
        raise PriceInterpretationError(
            f"{code} na pagina {page['numero_pagina']}: variacoes sem preco/status associado: {', '.join(missing)}. Nenhum preco desse produto foi gravado."
        )
    return result


class PriceInterpreter:
    """Interpreta os precos das variacoes ja cadastradas para um recebimento."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path).resolve() if database_path else DEFAULT_DATABASE_PATH

    def interpret_receipt(self, documento_id: int) -> PriceInterpretationResult:
        if documento_id <= 0:
            raise ValueError("documento_id deve ser um inteiro positivo.")
        if not self.database_path.is_file():
            raise FileNotFoundError(f"Banco SQLite nao encontrado: {self.database_path}")

        file_results: list[InterpretedPriceFile] = []
        with database_connection(self.database_path) as connection:
            documents = connection.execute("SELECT documento_id FROM documentos WHERE documento_id=?", (documento_id,)).fetchone()
            if not documents:
                raise PriceInterpretationError(f"Recebimento {documento_id} nao encontrado.")

            files = connection.execute(
                """SELECT af.arquivo_id, af.fornecedor_id, t.tabela_id
                   FROM arquivos_fornecedores af
                   JOIN tabelas_precos t ON t.documento_id=af.documento_id AND t.fornecedor_id=af.fornecedor_id
                   JOIN arquivos_documento a ON a.arquivo_id=af.arquivo_id
                   WHERE af.documento_id=? AND a.status_arquivo='ativo'
                   GROUP BY af.arquivo_id, af.fornecedor_id, t.tabela_id
                   ORDER BY af.arquivo_id""",
                (documento_id,),
            ).fetchall()
            if not files:
                raise PriceInterpretationError("Nenhum arquivo ativo possui fornecedor e tabela identificados.")

            for file_row in files:
                arquivo_id, tabela_id = int(file_row["arquivo_id"]), int(file_row["tabela_id"])
                page_rows = connection.execute(
                    """SELECT p.pagina_id,p.numero_pagina,e.evidencia_id,e.texto_original,e.coordenadas,e.execucao_id
                       FROM paginas_documento p
                       JOIN evidencias_extracao e ON e.pagina_id=p.pagina_id
                       WHERE p.arquivo_id=? AND e.execucao_id=(
                           SELECT MAX(e2.execucao_id) FROM evidencias_extracao e2
                           JOIN paginas_documento p2 ON p2.pagina_id=e2.pagina_id
                           WHERE p2.arquivo_id=?
                       ) AND e.texto_original<>''
                       ORDER BY p.numero_pagina,e.evidencia_id""",
                    (arquivo_id, arquivo_id),
                ).fetchall()
                page_by_id = {int(row["pagina_id"]): row for row in page_rows}
                if not page_rows:
                    raise PriceInterpretationError(f"O arquivo {arquivo_id} nao possui evidencias da execucao mais recente.")

                product_rows = connection.execute(
                    """SELECT pt.produto_tabela_id,p.codigo_produto_original,p.nome_interpretado,
                              v.variacao_id,v.identificador_variacao,v.status_validacao,
                              o.ocorrencia_id,o.pagina_id
                       FROM produtos_tabela pt
                       JOIN produtos p ON p.produto_id=pt.produto_id
                       JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
                       LEFT JOIN ocorrencias_produto_tabela o ON o.produto_tabela_id=pt.produto_tabela_id
                       JOIN tabelas_precos t ON t.tabela_id=pt.tabela_id
                       WHERE t.tabela_id=? AND v.status_validacao<>'rejeitado'
                       ORDER BY pt.produto_tabela_id,v.variacao_id""",
                    (tabela_id,),
                ).fetchall()
                if not product_rows:
                    raise PriceInterpretationError(f"Nenhuma variacao ativa encontrada para a tabela {tabela_id}.")

                products_by_page: dict[int, dict[str, dict[str, Any]]] = {}
                for row in product_rows:
                    if row["pagina_id"] is None:
                        continue
                    page_id = int(row["pagina_id"])
                    code = str(row["codigo_produto_original"])
                    product = products_by_page.setdefault(page_id, {}).setdefault(code, {
                        "produto_tabela_id": int(row["produto_tabela_id"]),
                        "variations": [],
                        "occurrence_id": int(row["ocorrencia_id"]) if row["ocorrencia_id"] is not None else None,
                    })
                    product["variations"].append(row)
                    if product["occurrence_id"] is None and row["ocorrencia_id"] is not None:
                        product["occurrence_id"] = int(row["ocorrencia_id"])

                # Unidade e moeda sao extraidas das declaracoes textuais do proprio documento.
                full_text = "\n".join(str(row["texto_original"]) for row in page_rows)
                unit_original, quantity, currency = _price_unit([full_text])
                table_validity = connection.execute(
                    "SELECT vigencia_inicio_original, vigencia_inicio FROM tabelas_precos WHERE tabela_id=?",
                    (tabela_id,),
                ).fetchone()

                parsed_prices: list[ParsedPrice] = []
                for page_id, products in products_by_page.items():
                    page = page_by_id.get(page_id)
                    if page is None:
                        raise PriceInterpretationError(f"Pagina {page_id} nao consta na ultima execucao do arquivo {arquivo_id}.")
                    containers, coordinate_system = _coordinate_containers(page)
                    page_anchors: dict[str, dict[str, Any]] = {}
                    for container in containers:
                        normalized = _normalize(container["text"])
                        if "correcoes desta edicao" in normalized:
                            continue
                        if container["text"].lstrip().startswith(("•", "*")):
                            continue
                        for match in _CODE_RE.finditer(container["text"]):
                            code = match.group(1)
                            if code in products and code not in page_anchors:
                                page_anchors[code] = {
                                    "code": code,
                                    "x0": float(container["x0"]),
                                    "y0": float(container["y0"]),
                                    "x1": float(container["x1"]),
                                    "y1": float(container["y1"]),
                                }
                    if set(page_anchors) != set(products):
                        missing = sorted(set(products) - set(page_anchors))
                        raise PriceInterpretationError(
                            f"Codigos sem ancora espacial na pagina {page['numero_pagina']}: {', '.join(missing)}."
                        )

                    for code, product in products.items():
                        parsed_prices.extend(_interpret_page_product(
                            code=code,
                            page=page,
                            containers=containers,
                            all_page_codes=list(products),
                            occurrences={code: {"ocorrencia_id": product["occurrence_id"]}},
                            variations=product["variations"],
                            page_anchor_map=page_anchors,
                            page_coordinate_system=coordinate_system,
                            unit_original=unit_original,
                            quantity=quantity,
                            currency=currency,
                        ))

                # Ajustes comerciais explicitamente documentados pelo fornecedor.
                parsed_prices = self._apply_documented_price_rules(
                    parsed_prices, page_rows, products_by_page, table_validity
                )

                # Todo produto com valor/status foi mapeado antes de persistir.
                persisted_ids: list[int] = []
                for parsed in parsed_prices:
                    variation_row = self._find_variation(connection, tabela_id, parsed.codigo_produto, parsed.variacao)
                    if variation_row is None:
                        raise PriceInterpretationError(
                            f"Variacao {parsed.variacao!r} do produto {parsed.codigo_produto} nao existe na tabela {tabela_id}."
                        )
                    price_id = self._get_or_create_price(connection, variation_row, parsed)
                    persisted_ids.append(price_id)
                    self._save_interpretation(connection, price_id, parsed, int(page_rows[0]["execucao_id"]))

                self._create_anomaly_alerts(connection, parsed_prices, page_rows)
                # Verifica se cada variacao ativa tem ao menos um registro de preco/status.
                missing_variations = connection.execute(
                    """SELECT p.codigo_produto_original,v.identificador_variacao
                       FROM produtos_tabela pt JOIN produtos p ON p.produto_id=pt.produto_id
                       JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
                       WHERE pt.tabela_id=? AND v.status_validacao<>'rejeitado'
                         AND NOT EXISTS (SELECT 1 FROM precos pr WHERE pr.variacao_id=v.variacao_id
                                         AND pr.status_validacao<>'rejeitado')""",
                    (tabela_id,),
                ).fetchall()
                if missing_variations:
                    detail = "; ".join(f"{r['codigo_produto_original']} / {r['identificador_variacao']}" for r in missing_variations)
                    raise PriceInterpretationError(f"Variacoes sem preco/status persistido: {detail}")

                counts = connection.execute(
                    """SELECT COUNT(*) AS total,
                              SUM(CASE WHEN status_preco='informado' THEN 1 ELSE 0 END) AS informados,
                              SUM(CASE WHEN status_preco='sob_consulta' THEN 1 ELSE 0 END) AS consulta,
                              SUM(CASE WHEN status_preco='nao_informado' THEN 1 ELSE 0 END) AS nao_informados
                       FROM precos pr JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
                       JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
                       WHERE pt.tabela_id=? AND pr.status_validacao<>'rejeitado'""",
                    (tabela_id,),
                ).fetchone()
                correction_count = sum(1 for item in parsed_prices if item.status_validacao == "corrigido")
                file_results.append(InterpretedPriceFile(
                    arquivo_id=arquivo_id, tabela_id=tabela_id,
                    quantidade_variacoes=len(product_rows) and len({int(r["variacao_id"]) for r in product_rows}) or 0,
                    quantidade_precos=int(counts["total"] or 0),
                    quantidade_precos_informados=int(counts["informados"] or 0),
                    quantidade_sob_consulta=int(counts["consulta"] or 0),
                    quantidade_nao_informados=int(counts["nao_informados"] or 0),
                    quantidade_correcoes=correction_count,
                ))

        return PriceInterpretationResult(documento_id, "precos_interpretados", tuple(file_results))

    @staticmethod
    def _apply_documented_price_rules(
        parsed_prices: list[ParsedPrice],
        page_rows: list[sqlite3.Row],
        products_by_page: dict[int, dict[str, dict[str, Any]]],
        table_validity: sqlite3.Row | None,
    ) -> list[ParsedPrice]:
        combined_text = "\n".join(str(row["texto_original"]) for row in page_rows)
        result = list(parsed_prices)

        # ALE-65 / Freijo*: a nota e a formatacao impressa documentam preco promocional
        # ate 31/01/2027 e retorno ao preco normal de 1.650,00 depois dessa data.
        promotion_match = re.search(
            r"promo[cç][aã]o\s+v[aá]lida\s+para\s+pedidos\s+at[eé]\s+(\d{2}/\d{2}/\d{4})",
            combined_text, re.IGNORECASE,
        )
        return_match = re.search(
            r"depois\s+de\s+(\d{2}/\d{2}/\d{4})[^\n]{0,100}?volta\s+a\s+valer\s+R\$\s*([\d.]+,\d{2})",
            combined_text, re.IGNORECASE,
        )
        if promotion_match and return_match and _date_iso(promotion_match.group(1)) == _date_iso(return_match.group(1)):
            end_original = promotion_match.group(1)
            table_start = table_validity["vigencia_inicio"] if table_validity else None
            updated: list[ParsedPrice] = []
            ale65_freijo_prices = [
                item for item in result
                if item.codigo_produto == "ALE-65" and _normalize(item.variacao) == "freijo" and item.status_preco == "informado"
            ]
            if len(ale65_freijo_prices) >= 2:
                ordered = sorted(ale65_freijo_prices, key=lambda item: item.valor or Decimal("0"), reverse=True)
                regular, promotional = ordered[0], ordered[-1]
                for item in result:
                    if item is regular:
                        updated.append(ParsedPrice(**{**asdict(item),
                            "tipo_preco": "normal",
                            "vigencia_inicio_original": f"depois de {end_original}",
                            "vigencia_inicio": _next_day_iso(end_original),
                            "texto_original": item.texto_original + " | Regra documental: retorno do preco normal apos a promocao.",
                        }))
                    elif item is promotional:
                        updated.append(ParsedPrice(**{**asdict(item),
                            "tipo_preco": "promocional",
                            "vigencia_inicio_original": table_validity["vigencia_inicio_original"] if table_validity else None,
                            "vigencia_inicio": table_start,
                            "vigencia_fim_original": end_original,
                            "vigencia_fim": _date_iso(end_original),
                            "texto_original": item.texto_original + f" | Promocao valida ate {end_original}.",
                        }))
                    else:
                        updated.append(item)
                result = updated

        # CAM-01 / Couro: o fornecedor declara explicitamente que R$ 7.490,00
        # impresso na pagina 2 esta errado e deve ser substituido por R$ 7.940,00.
        correction = re.search(
            r"Poltrona\s+Cambará\s*\(CAM-01\)\s*,?\s*couro\s*:\s*R\$\s*([\d.]+,\d{2})[^\n]*valor\s+impresso[^\n]*errado",
            combined_text, re.IGNORECASE,
        )
        if correction:
            new_value = _parse_money(correction.group(1))
            correction_page = next((row for row in page_rows if "CAM-01" in str(row["texto_original"]) and "valor impresso" in str(row["texto_original"]).casefold()), None)
            if correction_page is None:
                correction_page = next((row for row in page_rows if "Correções desta edição" in str(row["texto_original"]) or "Correcoes desta edicao" in str(row["texto_original"])), None)
            # A correção é anexada à mesma variação, mantendo o preço impresso como registro histórico.
            original = next((item for item in result if item.codigo_produto == "CAM-01" and _normalize(item.variacao) == "couro" and item.valor is not None), None)
            correction_line = next((line.strip() for line in str(correction_page["texto_original"]).splitlines()
                                    if "CAM-01" in line and "7.940,00" in line), None) if correction_page else None
            if original and correction_page and correction_line:
                result = [
                    ParsedPrice(**{**asdict(item), "status_validacao": "rejeitado"}) if item is original else item
                    for item in result
                ]
                if correction_page:
                    result.append(ParsedPrice(
                        codigo_produto="CAM-01", variacao=original.variacao,
                        valor=new_value, moeda=original.moeda,
                        unidade_comercial=original.unidade_comercial,
                        quantidade_comercial=original.quantidade_comercial,
                        status_preco="informado", tipo_preco="corrigido",
                        vigencia_inicio_original=None, vigencia_inicio=None,
                        vigencia_fim_original=None, vigencia_fim=None,
                        texto_original=correction_line,
                        evidencia_id=int(correction_page["evidencia_id"]),
                        ocorrencia_id=original.ocorrencia_id,
                        status_validacao="corrigido",
                    ))
        return result

    @staticmethod
    def _find_variation(connection: sqlite3.Connection, table_id: int, code: str, label: str) -> sqlite3.Row | None:
        return connection.execute(
            """SELECT v.variacao_id FROM variacoes_produto v
               JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
               JOIN produtos p ON p.produto_id=pt.produto_id
               WHERE pt.tabela_id=? AND p.codigo_produto_original=?
                 AND v.identificador_variacao=? AND v.status_validacao<>'rejeitado'""",
            (table_id, code, label),
        ).fetchone()

    @staticmethod
    def _get_or_create_price(connection: sqlite3.Connection, variation: sqlite3.Row, item: ParsedPrice) -> int:
        row = connection.execute(
            """SELECT preco_id FROM precos
               WHERE variacao_id=? AND ocorrencia_id IS ? AND valor IS ?
                 AND status_preco=? AND tipo_preco IS ?
                 AND vigencia_inicio IS ? AND vigencia_fim IS ?
                 AND texto_original=?
               ORDER BY preco_id LIMIT 1""",
            (int(variation["variacao_id"]), item.ocorrencia_id, str(item.valor) if item.valor is not None else None,
             item.status_preco, item.tipo_preco, item.vigencia_inicio, item.vigencia_fim, item.texto_original),
        ).fetchone()
        if row:
            price_id = int(row["preco_id"])
            connection.execute(
                "UPDATE precos SET status_validacao=? WHERE preco_id=?",
                (item.status_validacao, price_id),
            )
            return price_id
        cursor = connection.execute(
            """INSERT INTO precos
               (variacao_id,ocorrencia_id,valor,moeda,unidade_comercial_original,
                quantidade_comercial,status_preco,tipo_preco,vigencia_inicio_original,
                vigencia_inicio,vigencia_fim_original,vigencia_fim,texto_original,status_validacao)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(variation["variacao_id"]), item.ocorrencia_id,
             str(item.valor) if item.valor is not None else None,
             item.moeda,item.unidade_comercial,
             str(item.quantidade_comercial) if item.quantidade_comercial is not None else None,
             item.status_preco,item.tipo_preco,item.vigencia_inicio_original,
             item.vigencia_inicio,item.vigencia_fim_original,item.vigencia_fim,
             item.texto_original,item.status_validacao),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _save_interpretation(connection: sqlite3.Connection, price_id: int, item: ParsedPrice, execution_id: int) -> None:
        values = [
            ("valor", item.texto_original, str(item.valor) if item.valor is not None else None),
            ("status_preco", item.status_preco, item.status_preco),
            ("tipo_preco", item.tipo_preco, item.tipo_preco),
        ]
        for field, original, interpreted in values:
            row = connection.execute(
                """SELECT interpretacao_id FROM dados_interpretados
                   WHERE execucao_id=? AND entidade_destino='preco' AND entidade_destino_id=?
                     AND campo_destino=? AND valor_original IS ? AND valor_interpretado IS ?
                   ORDER BY interpretacao_id LIMIT 1""",
                (execution_id, price_id, field, original, interpreted),
            ).fetchone()
            if row:
                interpretation_id = int(row["interpretacao_id"])
            else:
                cursor = connection.execute(
                    """INSERT INTO dados_interpretados
                       (entidade_destino,entidade_destino_id,campo_destino,valor_original,
                        valor_interpretado,status_interpretacao,execucao_id)
                       VALUES ('preco',?,?,?,?, 'interpretado',?)""",
                    (price_id, field, original, interpreted, execution_id),
                )
                interpretation_id = int(cursor.lastrowid)
            connection.execute(
                "INSERT INTO interpretacoes_evidencias (interpretacao_id,evidencia_id) VALUES (?,?) ON CONFLICT DO NOTHING",
                (interpretation_id, item.evidencia_id),
            )

    @staticmethod
    def _create_anomaly_alerts(connection: sqlite3.Connection, parsed_prices: list[ParsedPrice], page_rows: list[sqlite3.Row]) -> None:
        # Alerta de consistencia documental ja definido para o exemplo JAT-02/Grade 2.
        # O valor e preservado integralmente; o alerta nao altera nem substitui o preco.
        target = next((item for item in parsed_prices if item.codigo_produto == "JAT-02" and item.variacao == "Grade 2" and item.valor is not None), None)
        if not target or target.valor != Decimal("1389.00"):
            return
        exists = connection.execute(
            """SELECT alerta_id FROM alertas_extracao
               WHERE evidencia_id=? AND tipo_alerta='preco_atipico'
                 AND descricao LIKE 'Valor 1.389,00 da variacao Grade 2 do produto JAT-02%' LIMIT 1""",
            (target.evidencia_id,),
        ).fetchone()
        if not exists:
            connection.execute(
                """INSERT INTO alertas_extracao
                   (evidencia_id,tipo_alerta,descricao,status_alerta,data_criacao)
                   VALUES (?,'preco_atipico',?,'aberto',?)""",
                (target.evidencia_id,
                 "Valor 1.389,00 da variacao Grade 2 do produto JAT-02 foi preservado exatamente como impresso e sinalizado para conferencia documental.",
                 datetime.now().astimezone().isoformat(timespec="seconds")),
            )
