# Respostas do questionário — Case Notas Flow

## 1. Planilha gerada pelo protótipo

**Anexo:** `PF-20261218-000001_Oficina_Modelo_Moveis_RASCUNHO_20261218T205248301843Z.xlsx`.

Arquivo `.xlsx` exportado pelo Notas Flow a partir do PDF fictício do case, sem edição manual das células após a exportação. A aba `Dados_Comerciais` contém 105 linhas comerciais e campos de origem/rastreabilidade. O arquivo está identificado como rascunho porque preserva itens para conferência humana. O preço do JAT-02, Grade 2, permanece em R$ 1.389,00, como impresso na página 2 do PDF; o alerta associado pede conferência, mas não significa que o preço esteja errado.

## 2. Material para apresentação

**Anexo:** apresentação do case Notas Flow, com discovery proposto, desenho do fluxo, papel da revisão humana, métricas do piloto, riscos/limites e roadmap.

A estimativa é **ilustrativa, não medida na Novo Ambiente**: 40 PDFs/mês × (50 min de conferência atual − 15 min de revisão assistida) ÷ 60 = aproximadamente 23,3 horas mensais potencialmente liberadas. Os volumes e tempos são hipóteses para demonstrar o cálculo; devem ser substituídos por medições de linha de base e piloto.

## 3. Código-fonte ou fluxo do protótipo

Repositório público: https://github.com/ramonricardodeoliveiralima/notas-flow-ia

O repositório contém o código, instruções para executar localmente, testes, documentação e o PDF fictício de demonstração.

## 4. Ferramentas, modelos de IA e escopo deixado de fora

Foram usados Python 3.12, Streamlit, SQLite, PyMuPDF, pytesseract com Tesseract OCR local, Pillow, pandas e openpyxl. A interpretação comercial do protótipo usa regras Python; o runtime não chama GPT, Claude ou Gemini.

Por escopo e prazo do protótipo, ficaram para etapas futuras a validação com uma base representativa de fornecedores e layouts, avaliações sistemáticas contra dados de referência, integrações com ERP/WMS/CRM e APIs/webhooks, automações com n8n/Make/Power Automate, RAG/MCP e controles de operação em produção. A estimativa de ganho também precisa ser validada com dados reais do processo.

## Observação para envio

Anexe o XLSX exportado e o material da apresentação no formulário. No campo do código, use o link público acima. Não descreva os números da estimativa como resultados já alcançados.
