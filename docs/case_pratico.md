# Case prático: PriceFlow AI

## Objetivo

Reduzir o trabalho manual de conferir e redigitar tabelas comerciais recebidas em PDF, mantendo evidência de origem e uma etapa de conferência humana antes de divulgar preços.

O PDF fornecido é fictício. O protótipo deve demonstrar o fluxo nele e tratar a extração como sugestão quando ainda não houve conferência humana.

## Descoberta do processo

Estas são perguntas para validar com Compras, cadastro de produtos e quem atualiza preços. Não presumir as respostas antes das entrevistas.

1. Quantos PDFs chegam por mês, por fornecedor e por recebimento? Como chegam e onde são guardados?
2. Quais campos são digitados hoje? Qual sistema/planilha recebe os dados e qual é o formato exigido?
3. Como se relacionam produto, configuração, acabamento, medida e preço? Um produto pode ter mais de um preço vigente?
4. Como são tratadas moedas, impostos, unidade comercial, validade, descontos, frete e correções de preço?
5. Que erros causam maior impacto? Como são encontrados, corrigidos e comunicados?
6. Quais PDFs são digitais, digitalizados, tabelas em imagem ou mistos? Quais fornecedores mudam o layout?
7. Quem pode aprovar uma extração? Quais casos precisam ser escalados? Há segregação entre quem revisa e quem publica?
8. Qual é o tempo atual por tabela e o tempo aceitável? Como é medida a qualidade dos dados publicados?
9. Há dados sensíveis, regras de retenção, auditoria, controle de acesso ou exigência de operação sem nuvem?
10. Como o Excel é consumido no Power BI/Power Query? Quais nomes de coluna e regras de atualização não podem mudar?

## Métricas para a linha de base e o piloto

- Tempo entre recebimento do PDF e tabela disponível para uso.
- Percentual de campos corretos por tipo: código, produto, variação, preço, unidade e validade.
- Percentual de campos encaminhados para revisão humana e tempo médio de revisão.
- Erros críticos publicados, retrabalho e duplicidade de recebimentos.
- Cobertura: quantidade de fornecedores e layouts atendidos sem regra específica.
- Taxa de PDFs processados sem intervenção técnica e custo/tempo de processamento.

No piloto, medir cada campo contra uma referência conferida manualmente. Definir metas com as áreas após a linha de base; não usar uma taxa de acerto presumida.

## Desenho da solução

```mermaid
flowchart LR
    A[Receber PDFs] --> B[Extrair texto e OCR]
    B --> C[Interpretar fornecedor, produtos, variações, preços e condições]
    C --> D[Validar regras e anexar evidências]
    D --> E{Confiável e consistente?}
    E -- Não --> F[Revisão humana e correção rastreada]
    E -- Sim --> G[Conferência humana]
    F --> G
    G --> H[Excel aprovado e histórico]
```

### Automação e decisão humana

- **OCR e layout:** detectar texto nativo, reconhecer páginas digitalizadas e guardar página, coordenadas, método e confiança.
- **Interpretação assistida:** sugerir fornecedor, tabela, produto, variação, preço e condição; preservar texto original e evidência.
- **Regras determinísticas:** validar tipos, moeda e datas, vínculos entre fornecedor/tabela/produto/preço, duplicidades e estados de revisão.
- **Pessoa revisora:** confirmar ou corrigir ambiguidades, baixa confiança, preços atípicos, novos layouts e exceções comerciais. Correções devem registrar valor anterior, novo valor, responsável e data.
- **Publicação:** exportar uma linha por variação e período de vigência de preço na aba `Dados_Comerciais`; repetir condições gerais, incluir código PF e origem da evidência. A prévia do protótipo deve estar marcada como não validada; o Excel final só pode conter dados aprovados.

## Critérios de aceite do protótipo

1. Processar o PDF fictício da pasta do projeto sem alterar o original.
2. Apresentar produto, variação e preço em uma planilha `.xlsx` com aba `Dados_Comerciais`.
3. Preservar condições comerciais gerais e rastreabilidade para recebimento PF, arquivo, página e evidência.
4. Sinalizar pendências e permitir confirmação/correção humana antes do Excel final.
5. Não incluir silenciosamente registros rejeitados e não representar rascunho como dado aprovado.
6. Demonstrar o fluxo local e documentar como executar e conferir o resultado.

## Limites do case

O exemplo fictício demonstra viabilidade técnica, não comprova cobertura de todos os fornecedores, layouts ou regras comerciais. A expansão deve ser guiada pelas entrevistas, referência de dados conferida e métricas do piloto.
