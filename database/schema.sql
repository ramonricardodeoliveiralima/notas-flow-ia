-- PriceFlow AI | Esquema inicial do banco SQLite
-- Versao: 1
-- Este arquivo cria a estrutura inicial sem apagar dados existentes.
-- Toda conexao da aplicacao tambem deve habilitar PRAGMA foreign_keys = ON.

PRAGMA foreign_keys = ON;

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS schema_migrations (
    versao          INTEGER PRIMARY KEY,
    descricao       TEXT NOT NULL,
    aplicada_em     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documentos (
    documento_id        INTEGER PRIMARY KEY,
    codigo_pf           TEXT NOT NULL UNIQUE,
    data_recebimento    TEXT NOT NULL,
    status_processamento TEXT NOT NULL DEFAULT 'aguardando'
        CHECK (status_processamento IN (
            'aguardando', 'processando', 'concluido',
            'concluido_com_pendencias', 'erro'
        )),
    status_documento    TEXT NOT NULL DEFAULT 'ativo'
        CHECK (status_documento IN ('ativo', 'arquivado', 'cancelado')),
    data_criacao        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arquivos_documento (
    arquivo_id          INTEGER PRIMARY KEY,
    documento_id        INTEGER NOT NULL,
    nome_original       TEXT NOT NULL,
    caminho_arquivo     TEXT NOT NULL,
    hash_sha256         TEXT NOT NULL CHECK (length(hash_sha256) = 64),
    quantidade_paginas  INTEGER CHECK (quantidade_paginas IS NULL OR quantidade_paginas > 0),
    status_processamento TEXT NOT NULL DEFAULT 'recebido'
        CHECK (status_processamento IN (
            'recebido', 'aguardando_leitura', 'extraindo_texto',
            'executando_ocr', 'extraido', 'falha_leitura'
        )),
    status_arquivo      TEXT NOT NULL DEFAULT 'ativo'
        CHECK (status_arquivo IN ('ativo', 'arquivado')),
    data_recebimento    TEXT NOT NULL,
    UNIQUE (arquivo_id, documento_id),
    FOREIGN KEY (documento_id) REFERENCES documentos(documento_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS paginas_documento (
    pagina_id           INTEGER PRIMARY KEY,
    arquivo_id          INTEGER NOT NULL,
    numero_pagina       INTEGER NOT NULL CHECK (numero_pagina > 0),
    tipo_conteudo       TEXT CHECK (tipo_conteudo IS NULL OR tipo_conteudo IN ('texto', 'imagem', 'misto')),
    status_extracao     TEXT,
    UNIQUE (arquivo_id, numero_pagina),
    FOREIGN KEY (arquivo_id) REFERENCES arquivos_documento(arquivo_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS fornecedores (
    fornecedor_id      INTEGER PRIMARY KEY,
    razao_social       TEXT,
    nome_fantasia      TEXT,
    cnpj               TEXT,
    endereco_original  TEXT,
    contato_original   TEXT,
    status_cadastro    TEXT NOT NULL DEFAULT 'pendente'
        CHECK (status_cadastro IN ('identificado', 'confirmado', 'pendente', 'incompleto')),
    data_criacao       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fornecedores_documento (
    fornecedor_documento_id INTEGER PRIMARY KEY,
    documento_id            INTEGER NOT NULL,
    fornecedor_id           INTEGER NOT NULL,
    status_identificacao     TEXT NOT NULL DEFAULT 'pendente'
        CHECK (status_identificacao IN ('confirmado', 'pendente')),
    UNIQUE (documento_id, fornecedor_id),
    UNIQUE (documento_id, fornecedor_id, fornecedor_documento_id),
    FOREIGN KEY (documento_id) REFERENCES documentos(documento_id) ON DELETE RESTRICT,
    FOREIGN KEY (fornecedor_id) REFERENCES fornecedores(fornecedor_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS arquivos_fornecedores (
    arquivo_fornecedor_id   INTEGER PRIMARY KEY,
    arquivo_id              INTEGER NOT NULL,
    documento_id            INTEGER NOT NULL,
    fornecedor_id           INTEGER NOT NULL,
    status_identificacao     TEXT NOT NULL DEFAULT 'pendente'
        CHECK (status_identificacao IN ('confirmado', 'pendente')),
    UNIQUE (arquivo_id, fornecedor_id),
    FOREIGN KEY (arquivo_id, documento_id)
        REFERENCES arquivos_documento(arquivo_id, documento_id) ON DELETE RESTRICT,
    FOREIGN KEY (documento_id, fornecedor_id)
        REFERENCES fornecedores_documento(documento_id, fornecedor_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS execucoes_processamento (
    execucao_id         INTEGER PRIMARY KEY,
    documento_id        INTEGER NOT NULL,
    numero_execucao     INTEGER NOT NULL CHECK (numero_execucao > 0),
    versao_motor        TEXT,
    status_execucao     TEXT NOT NULL DEFAULT 'aguardando'
        CHECK (status_execucao IN (
            'aguardando', 'processando', 'concluida',
            'concluida_com_pendencias', 'erro', 'cancelada'
        )),
    data_inicio         TEXT NOT NULL,
    data_fim            TEXT,
    UNIQUE (documento_id, numero_execucao),
    UNIQUE (execucao_id, documento_id),
    FOREIGN KEY (documento_id) REFERENCES documentos(documento_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS tabelas_precos (
    tabela_id               INTEGER PRIMARY KEY,
    fornecedor_id           INTEGER NOT NULL,
    documento_id            INTEGER NOT NULL,
    numero_tabela_original  TEXT,
    data_emissao_original   TEXT,
    data_emissao            TEXT,
    vigencia_inicio_original TEXT,
    vigencia_inicio         TEXT,
    vigencia_fim_original   TEXT,
    vigencia_fim            TEXT,
    tipo_tabela             TEXT,
    tabela_substituida_id   INTEGER,
    status_validacao        TEXT NOT NULL DEFAULT 'nao_validado'
        CHECK (status_validacao IN ('nao_validado', 'pendente', 'validado', 'corrigido', 'rejeitado')),
    UNIQUE (tabela_id, documento_id, fornecedor_id),
    FOREIGN KEY (documento_id, fornecedor_id)
        REFERENCES fornecedores_documento(documento_id, fornecedor_id) ON DELETE RESTRICT,
    FOREIGN KEY (tabela_substituida_id) REFERENCES tabelas_precos(tabela_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS produtos (
    produto_id              INTEGER PRIMARY KEY,
    fornecedor_id           INTEGER NOT NULL,
    codigo_produto_original TEXT,
    nome_interpretado       TEXT,
    status_identificacao    TEXT NOT NULL DEFAULT 'pendente'
        CHECK (status_identificacao IN ('confirmado', 'pendente', 'nao_identificado')),
    FOREIGN KEY (fornecedor_id) REFERENCES fornecedores(fornecedor_id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_produto_fornecedor_codigo
    ON produtos (fornecedor_id, codigo_produto_original)
    WHERE codigo_produto_original IS NOT NULL;

CREATE TABLE IF NOT EXISTS produtos_tabela (
    produto_tabela_id       INTEGER PRIMARY KEY,
    produto_id              INTEGER NOT NULL,
    tabela_id               INTEGER NOT NULL,
    descricao_interpretada  TEXT,
    status_validacao        TEXT NOT NULL DEFAULT 'nao_validado'
        CHECK (status_validacao IN ('nao_validado', 'pendente', 'validado', 'corrigido', 'rejeitado')),
    UNIQUE (produto_id, tabela_id),
    UNIQUE (produto_tabela_id, tabela_id),
    FOREIGN KEY (produto_id) REFERENCES produtos(produto_id) ON DELETE RESTRICT,
    FOREIGN KEY (tabela_id) REFERENCES tabelas_precos(tabela_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS ocorrencias_produto_tabela (
    ocorrencia_id       INTEGER PRIMARY KEY,
    produto_tabela_id   INTEGER NOT NULL,
    pagina_id           INTEGER NOT NULL,
    nome_original       TEXT,
    codigo_original     TEXT,
    descricao_original  TEXT,
    texto_linha_original TEXT,
    coordenadas         TEXT,
    ordem_na_pagina     INTEGER CHECK (ordem_na_pagina IS NULL OR ordem_na_pagina > 0),
    UNIQUE (ocorrencia_id, produto_tabela_id),
    FOREIGN KEY (produto_tabela_id) REFERENCES produtos_tabela(produto_tabela_id) ON DELETE RESTRICT,
    FOREIGN KEY (pagina_id) REFERENCES paginas_documento(pagina_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS variacoes_produto (
    variacao_id             INTEGER PRIMARY KEY,
    produto_tabela_id       INTEGER NOT NULL,
    identificador_variacao  TEXT,
    status_validacao        TEXT NOT NULL DEFAULT 'nao_validado'
        CHECK (status_validacao IN ('nao_validado', 'pendente', 'validado', 'corrigido', 'rejeitado')),
    UNIQUE (variacao_id, produto_tabela_id),
    FOREIGN KEY (produto_tabela_id) REFERENCES produtos_tabela(produto_tabela_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS atributos_variacao (
    atributo_id         INTEGER PRIMARY KEY,
    variacao_id         INTEGER NOT NULL,
    nome_original       TEXT NOT NULL,
    tipo_interpretado   TEXT,
    funcao              TEXT,
    valor_interpretado  TEXT,
    ordem_atributo      INTEGER CHECK (ordem_atributo IS NULL OR ordem_atributo > 0),
    FOREIGN KEY (variacao_id) REFERENCES variacoes_produto(variacao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS dimensoes (
    dimensao_id          INTEGER PRIMARY KEY,
    produto_tabela_id    INTEGER,
    variacao_id          INTEGER,
    dimensoes_original   TEXT,
    largura              NUMERIC,
    profundidade        NUMERIC,
    altura               NUMERIC,
    diametro             NUMERIC,
    comprimento          NUMERIC,
    espessura            NUMERIC,
    altura_assento       NUMERIC,
    unidade_original     TEXT,
    ordem_medidas        TEXT,
    tolerancia_medidas   TEXT,
    status_dimensoes     TEXT NOT NULL DEFAULT 'nao_informado'
        CHECK (status_dimensoes IN ('informado', 'nao_informado', 'ilegivel', 'nao_aplicavel', 'pendente_validacao')),
    CHECK (
        (produto_tabela_id IS NOT NULL AND variacao_id IS NULL)
        OR (produto_tabela_id IS NULL AND variacao_id IS NOT NULL)
    ),
    FOREIGN KEY (produto_tabela_id) REFERENCES produtos_tabela(produto_tabela_id) ON DELETE RESTRICT,
    FOREIGN KEY (variacao_id) REFERENCES variacoes_produto(variacao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS precos (
    preco_id                    INTEGER PRIMARY KEY,
    variacao_id                 INTEGER NOT NULL,
    ocorrencia_id               INTEGER,
    valor                       NUMERIC,
    moeda                       TEXT,
    unidade_comercial_original  TEXT,
    quantidade_comercial        NUMERIC,
    status_preco                TEXT NOT NULL DEFAULT 'nao_informado'
        CHECK (status_preco IN ('informado', 'sob_consulta', 'nao_informado', 'ilegivel', 'nao_aplicavel', 'pendente_validacao')),
    tipo_preco                  TEXT,
    vigencia_inicio_original    TEXT,
    vigencia_inicio             TEXT,
    vigencia_fim_original       TEXT,
    vigencia_fim                TEXT,
    texto_original              TEXT,
    status_validacao            TEXT NOT NULL DEFAULT 'nao_validado'
        CHECK (status_validacao IN ('nao_validado', 'pendente', 'validado', 'corrigido', 'rejeitado')),
    CHECK (valor IS NULL OR typeof(valor) IN ('integer', 'real', 'numeric')),
    CHECK (quantidade_comercial IS NULL OR quantidade_comercial >= 0),
    FOREIGN KEY (variacao_id) REFERENCES variacoes_produto(variacao_id) ON DELETE RESTRICT,
    FOREIGN KEY (ocorrencia_id) REFERENCES ocorrencias_produto_tabela(ocorrencia_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS condicoes_comerciais (
    condicao_id             INTEGER PRIMARY KEY,
    documento_id            INTEGER NOT NULL,
    tabela_id               INTEGER,
    produto_tabela_id       INTEGER,
    variacao_id             INTEGER,
    preco_id                INTEGER,
    tipo_condicao           TEXT,
    escopo                  TEXT NOT NULL
        CHECK (escopo IN ('documento', 'tabela', 'produto', 'variacao', 'preco', 'nao_identificado')),
    texto_original          TEXT NOT NULL,
    interpretacao           TEXT,
    vigencia_inicio_original TEXT,
    vigencia_inicio         TEXT,
    vigencia_fim_original   TEXT,
    vigencia_fim            TEXT,
    status_validacao        TEXT NOT NULL DEFAULT 'nao_validado'
        CHECK (status_validacao IN ('nao_validado', 'pendente', 'validado', 'corrigido', 'rejeitado')),
    CHECK (
        (escopo = 'documento' AND tabela_id IS NULL AND produto_tabela_id IS NULL AND variacao_id IS NULL AND preco_id IS NULL)
        OR (escopo = 'tabela' AND tabela_id IS NOT NULL AND produto_tabela_id IS NULL AND variacao_id IS NULL AND preco_id IS NULL)
        OR (escopo = 'produto' AND tabela_id IS NULL AND produto_tabela_id IS NOT NULL AND variacao_id IS NULL AND preco_id IS NULL)
        OR (escopo = 'variacao' AND tabela_id IS NULL AND produto_tabela_id IS NULL AND variacao_id IS NOT NULL AND preco_id IS NULL)
        OR (escopo = 'preco' AND tabela_id IS NULL AND produto_tabela_id IS NULL AND variacao_id IS NULL AND preco_id IS NOT NULL)
        OR (escopo = 'nao_identificado' AND tabela_id IS NULL AND produto_tabela_id IS NULL AND variacao_id IS NULL AND preco_id IS NULL)
    ),
    FOREIGN KEY (documento_id) REFERENCES documentos(documento_id) ON DELETE RESTRICT,
    FOREIGN KEY (tabela_id) REFERENCES tabelas_precos(tabela_id) ON DELETE RESTRICT,
    FOREIGN KEY (produto_tabela_id) REFERENCES produtos_tabela(produto_tabela_id) ON DELETE RESTRICT,
    FOREIGN KEY (variacao_id) REFERENCES variacoes_produto(variacao_id) ON DELETE RESTRICT,
    FOREIGN KEY (preco_id) REFERENCES precos(preco_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS evidencias_extracao (
    evidencia_id      INTEGER PRIMARY KEY,
    pagina_id         INTEGER NOT NULL,
    execucao_id       INTEGER NOT NULL,
    texto_original    TEXT NOT NULL,
    coordenadas       TEXT,
    confianca_ocr     NUMERIC CHECK (confianca_ocr IS NULL OR (confianca_ocr >= 0 AND confianca_ocr <= 100)),
    metodo_extracao   TEXT NOT NULL CHECK (metodo_extracao IN ('texto_nativo', 'ocr')),
    data_extracao     TEXT NOT NULL,
    FOREIGN KEY (pagina_id) REFERENCES paginas_documento(pagina_id) ON DELETE RESTRICT,
    FOREIGN KEY (execucao_id) REFERENCES execucoes_processamento(execucao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS dados_interpretados (
    interpretacao_id          INTEGER PRIMARY KEY,
    entidade_destino          TEXT NOT NULL
        CHECK (entidade_destino IN ('fornecedor', 'tabela', 'produto', 'produto_tabela', 'variacao', 'atributo', 'dimensao', 'preco', 'condicao')),
    entidade_destino_id       INTEGER,
    campo_destino             TEXT NOT NULL,
    valor_original            TEXT,
    valor_interpretado        TEXT,
    confianca_interpretacao   NUMERIC CHECK (confianca_interpretacao IS NULL OR (confianca_interpretacao >= 0 AND confianca_interpretacao <= 100)),
    status_interpretacao      TEXT NOT NULL DEFAULT 'pendente_validacao'
        CHECK (status_interpretacao IN ('interpretado', 'confirmado', 'ambiguo', 'pendente_validacao', 'rejeitado')),
    execucao_id               INTEGER NOT NULL,
    FOREIGN KEY (execucao_id) REFERENCES execucoes_processamento(execucao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS interpretacoes_evidencias (
    interpretacao_evidencia_id INTEGER PRIMARY KEY,
    interpretacao_id           INTEGER NOT NULL,
    evidencia_id               INTEGER NOT NULL,
    UNIQUE (interpretacao_id, evidencia_id),
    FOREIGN KEY (interpretacao_id) REFERENCES dados_interpretados(interpretacao_id) ON DELETE RESTRICT,
    FOREIGN KEY (evidencia_id) REFERENCES evidencias_extracao(evidencia_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS revisoes_humanas (
    revisao_id         INTEGER PRIMARY KEY,
    interpretacao_id   INTEGER NOT NULL,
    acao               TEXT NOT NULL CHECK (acao IN ('confirmar', 'corrigir', 'manter_pendente', 'rejeitar')),
    justificativa      TEXT,
    responsavel        TEXT,
    data_revisao       TEXT NOT NULL,
    FOREIGN KEY (interpretacao_id) REFERENCES dados_interpretados(interpretacao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS correcoes_humanas (
    correcao_id       INTEGER PRIMARY KEY,
    revisao_id        INTEGER NOT NULL UNIQUE,
    valor_anterior    TEXT,
    valor_novo        TEXT NOT NULL,
    data_correcao     TEXT NOT NULL,
    FOREIGN KEY (revisao_id) REFERENCES revisoes_humanas(revisao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS resultados_validacao (
    validacao_id       INTEGER PRIMARY KEY,
    interpretacao_id   INTEGER NOT NULL,
    tipo_validacao     TEXT NOT NULL,
    resultado          TEXT NOT NULL CHECK (resultado IN ('aprovado', 'alerta', 'erro')),
    mensagem           TEXT,
    data_validacao     TEXT NOT NULL,
    FOREIGN KEY (interpretacao_id) REFERENCES dados_interpretados(interpretacao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS alertas_extracao (
    alerta_id          INTEGER PRIMARY KEY,
    evidencia_id       INTEGER,
    interpretacao_id   INTEGER,
    tipo_alerta        TEXT NOT NULL,
    descricao          TEXT NOT NULL,
    status_alerta      TEXT NOT NULL DEFAULT 'aberto'
        CHECK (status_alerta IN ('aberto', 'em_revisao', 'resolvido')),
    data_criacao       TEXT NOT NULL,
    data_resolucao     TEXT,
    CHECK (evidencia_id IS NOT NULL OR interpretacao_id IS NOT NULL),
    FOREIGN KEY (evidencia_id) REFERENCES evidencias_extracao(evidencia_id) ON DELETE RESTRICT,
    FOREIGN KEY (interpretacao_id) REFERENCES dados_interpretados(interpretacao_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS exportacoes (
    exportacao_id        INTEGER PRIMARY KEY,
    documento_id         INTEGER NOT NULL,
    fornecedor_id        INTEGER NOT NULL,
    nome_arquivo         TEXT NOT NULL,
    caminho_arquivo      TEXT NOT NULL,
    data_exportacao      TEXT NOT NULL,
    quantidade_registros INTEGER NOT NULL DEFAULT 0 CHECK (quantidade_registros >= 0),
    status_exportacao    TEXT NOT NULL DEFAULT 'concluida'
        CHECK (status_exportacao IN ('concluida', 'erro')),
    FOREIGN KEY (documento_id, fornecedor_id)
        REFERENCES fornecedores_documento(documento_id, fornecedor_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS itens_exportacao (
    item_exportacao_id INTEGER PRIMARY KEY,
    exportacao_id      INTEGER NOT NULL,
    preco_id           INTEGER NOT NULL,
    data_inclusao      TEXT NOT NULL,
    UNIQUE (exportacao_id, preco_id),
    FOREIGN KEY (exportacao_id) REFERENCES exportacoes(exportacao_id) ON DELETE RESTRICT,
    FOREIGN KEY (preco_id) REFERENCES precos(preco_id) ON DELETE RESTRICT
);

-- Indices de consulta e rastreabilidade.
CREATE INDEX IF NOT EXISTS ix_arquivo_hash ON arquivos_documento(hash_sha256);
CREATE INDEX IF NOT EXISTS ix_arquivo_documento ON arquivos_documento(documento_id);
CREATE INDEX IF NOT EXISTS ix_pagina_arquivo ON paginas_documento(arquivo_id);
CREATE INDEX IF NOT EXISTS ix_tabela_fornecedor ON tabelas_precos(fornecedor_id);
CREATE INDEX IF NOT EXISTS ix_tabela_documento ON tabelas_precos(documento_id);
CREATE INDEX IF NOT EXISTS ix_produto_fornecedor ON produtos(fornecedor_id);
CREATE INDEX IF NOT EXISTS ix_variacao_produto_tabela ON variacoes_produto(produto_tabela_id);
CREATE INDEX IF NOT EXISTS ix_preco_variacao ON precos(variacao_id);
CREATE INDEX IF NOT EXISTS ix_preco_status ON precos(status_validacao, status_preco);
CREATE INDEX IF NOT EXISTS ix_condicao_documento_escopo ON condicoes_comerciais(documento_id, escopo);
CREATE INDEX IF NOT EXISTS ix_evidencia_pagina ON evidencias_extracao(pagina_id);
CREATE INDEX IF NOT EXISTS ix_interpretacao_execucao ON dados_interpretados(execucao_id);
CREATE INDEX IF NOT EXISTS ix_alerta_status ON alertas_extracao(status_alerta);
CREATE INDEX IF NOT EXISTS ix_documento_status ON documentos(status_processamento);
CREATE INDEX IF NOT EXISTS ix_exportacao_documento_fornecedor ON exportacoes(documento_id, fornecedor_id);

-- Garante que um produto só seja associado a tabela do mesmo fornecedor.
CREATE TRIGGER IF NOT EXISTS trg_produto_tabela_fornecedor_insert
BEFORE INSERT ON produtos_tabela
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM produtos p
        JOIN tabelas_precos t ON t.tabela_id = NEW.tabela_id
        WHERE p.produto_id = NEW.produto_id
          AND p.fornecedor_id = t.fornecedor_id
    ) THEN RAISE(ABORT, 'Produto e tabela devem pertencer ao mesmo fornecedor') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_produto_tabela_fornecedor_update
BEFORE UPDATE OF produto_id, tabela_id ON produtos_tabela
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM produtos p
        JOIN tabelas_precos t ON t.tabela_id = NEW.tabela_id
        WHERE p.produto_id = NEW.produto_id
          AND p.fornecedor_id = t.fornecedor_id
    ) THEN RAISE(ABORT, 'Produto e tabela devem pertencer ao mesmo fornecedor') END;
END;

-- Garante que a página da ocorrência pertence ao mesmo recebimento da tabela.
CREATE TRIGGER IF NOT EXISTS trg_ocorrencia_pagina_documento_insert
BEFORE INSERT ON ocorrencias_produto_tabela
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM produtos_tabela pt
        JOIN tabelas_precos t ON t.tabela_id = pt.tabela_id
        JOIN paginas_documento pg ON pg.pagina_id = NEW.pagina_id
        JOIN arquivos_documento ar ON ar.arquivo_id = pg.arquivo_id
        WHERE pt.produto_tabela_id = NEW.produto_tabela_id
          AND ar.documento_id = t.documento_id
    ) THEN RAISE(ABORT, 'A pagina da ocorrencia deve pertencer ao recebimento da tabela') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_ocorrencia_pagina_documento_update
BEFORE UPDATE OF produto_tabela_id, pagina_id ON ocorrencias_produto_tabela
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM produtos_tabela pt
        JOIN tabelas_precos t ON t.tabela_id = pt.tabela_id
        JOIN paginas_documento pg ON pg.pagina_id = NEW.pagina_id
        JOIN arquivos_documento ar ON ar.arquivo_id = pg.arquivo_id
        WHERE pt.produto_tabela_id = NEW.produto_tabela_id
          AND ar.documento_id = t.documento_id
    ) THEN RAISE(ABORT, 'A pagina da ocorrencia deve pertencer ao recebimento da tabela') END;
END;

-- Garante que variacao e ocorrencia associadas a um preco representam o mesmo produto na tabela.
CREATE TRIGGER IF NOT EXISTS trg_preco_ocorrencia_variacao_insert
BEFORE INSERT ON precos
WHEN NEW.ocorrencia_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM ocorrencias_produto_tabela op
        JOIN variacoes_produto v ON v.variacao_id = NEW.variacao_id
        WHERE op.ocorrencia_id = NEW.ocorrencia_id
          AND op.produto_tabela_id = v.produto_tabela_id
    ) THEN RAISE(ABORT, 'A ocorrencia e a variacao devem pertencer ao mesmo produto na tabela') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_preco_ocorrencia_variacao_update
BEFORE UPDATE OF ocorrencia_id, variacao_id ON precos
WHEN NEW.ocorrencia_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM ocorrencias_produto_tabela op
        JOIN variacoes_produto v ON v.variacao_id = NEW.variacao_id
        WHERE op.ocorrencia_id = NEW.ocorrencia_id
          AND op.produto_tabela_id = v.produto_tabela_id
    ) THEN RAISE(ABORT, 'A ocorrencia e a variacao devem pertencer ao mesmo produto na tabela') END;
END;

-- Garante que evidencias relacionem pagina e execucao do mesmo recebimento.
CREATE TRIGGER IF NOT EXISTS trg_evidencia_documento_insert
BEFORE INSERT ON evidencias_extracao
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM paginas_documento pg
        JOIN arquivos_documento ar ON ar.arquivo_id = pg.arquivo_id
        JOIN execucoes_processamento ex ON ex.execucao_id = NEW.execucao_id
        WHERE pg.pagina_id = NEW.pagina_id
          AND ar.documento_id = ex.documento_id
    ) THEN RAISE(ABORT, 'A evidencia e a execucao devem pertencer ao mesmo recebimento') END;
END;

-- Impede incluir no Excel preco pendente/nao validado ou de outro fornecedor/recebimento.
CREATE TRIGGER IF NOT EXISTS trg_item_exportacao_validado_insert
BEFORE INSERT ON itens_exportacao
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM precos p
        JOIN variacoes_produto v ON v.variacao_id = p.variacao_id
        JOIN produtos_tabela pt ON pt.produto_tabela_id = v.produto_tabela_id
        JOIN tabelas_precos t ON t.tabela_id = pt.tabela_id
        JOIN exportacoes e ON e.exportacao_id = NEW.exportacao_id
        WHERE p.preco_id = NEW.preco_id
          AND p.status_validacao IN ('validado', 'corrigido')
          AND t.fornecedor_id = e.fornecedor_id
          AND t.documento_id = e.documento_id
    ) THEN RAISE(ABORT, 'Somente precos validados do fornecedor e recebimento podem ser exportados') END;
END;

-- Uma correcao de valor deve corresponder a uma revisao com acao corrigir.
CREATE TRIGGER IF NOT EXISTS trg_correcao_acao_insert
BEFORE INSERT ON correcoes_humanas
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM revisoes_humanas r
        WHERE r.revisao_id = NEW.revisao_id AND r.acao = 'corrigir'
    ) THEN RAISE(ABORT, 'Correcao de valor exige revisao humana com acao corrigir') END;
END;

INSERT OR IGNORE INTO schema_migrations (versao, descricao, aplicada_em)
VALUES (1, 'Criacao inicial do esquema PriceFlow AI', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

PRAGMA user_version = 1;

COMMIT;
