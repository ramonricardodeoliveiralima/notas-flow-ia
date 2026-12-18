# Notas Flow

Protótipo local para converter tabelas comerciais em PDF em dados estruturados e uma planilha XLSX revisável.

## Como funciona

1. Envie um ou mais PDFs pela interface Streamlit.
2. O fluxo extrai texto e usa Tesseract OCR local nas páginas escaneadas.
3. Interpretadores Python baseados em regras identificam fornecedor, produto, variação, preço e condições.
4. A validação registra evidências e sinaliza informações para conferência humana.
5. A exportação final gera uma aba `Dados_Comerciais` depois que as pendências são revisadas.

O protótipo não usa GPT, Claude ou Gemini no processamento. O arquivo em `examples/tabela_precos_ficticia.pdf` é a amostra fictícia do case, sem dados de fornecedor real. O resultado demonstra o fluxo em um documento, não cobertura universal de fornecedores ou layouts.

## Requisitos

- Windows e Python 3.12
- Tesseract OCR instalado. O caminho atual do executável está configurado em `ocr_engine.py` como `C:\Program Files\Tesseract-OCR\tesseract.exe`.
- Dependências de `requirements.txt`

## Executar

No PowerShell, na pasta deste repositório:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Abra `http://localhost:8501`. Envie `examples/tabela_precos_ficticia.pdf` para testar o fluxo. Para isolar um teste do banco SQLite padrão, defina antes `PRICEFLOW_DB_PATH`, por exemplo:

```powershell
$env:PRICEFLOW_DB_PATH = Join-Path $env:TEMP 'notas_flow_teste.db'
```

## Estrutura

- `app.py`: interface e etapas do fluxo.
- `pipeline.py`: orquestração dos interpretadores.
- `pdf_processor.py`, `ocr_engine.py`, `layout_analyzer.py`, `text_normalizer.py`: extração e preparação do conteúdo.
- `commercial_interpreter.py`, `product_interpreter.py`, `price_interpreter.py`, `condition_interpreter.py`: interpretação comercial.
- `validation_service.py`, `review_service.py`: validação e decisões humanas.
- `database/`: conexão e schema SQLite.
- `excel_exporter.py`: montagem da planilha XLSX.
- `examples/`: amostra fictícia do case.
- `tests/`: testes automatizados.
- `docs/`: case, guias e materiais de apoio.

## Qualidade e limites

A revisão humana continua necessária antes de publicar os preços. Novos fornecedores, layouts e condições precisam ser validados contra uma referência conferida. A aplicação é local e ainda não inclui autenticação multiusuário, integrações ERP/WMS/CRM, implantação gerenciada ou monitoramento de produção.

## Testes

Execute a suíte com `python -m pytest`. O histórico do projeto registra 46 testes aprovados no Windows antes desta preparação; a suíte não foi reexecutada nesta etapa.
