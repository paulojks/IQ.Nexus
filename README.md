# IQ.NEXUS Market

Painel de **análise de mercado e simulação (paper trading)** reconstruído a partir do IQ.NEXUS original.

## O que funciona

- Dados públicos de forex, cripto e ouro via endpoint de gráficos do Yahoo Finance, sem chave de API.
- Ativos: EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD, EURGBP, BTCUSD, ETHUSD e XAUUSD.
- Timeframes: 1m, 5m, 15m, 30m, 1h, 4h e 1d.
- Indicadores calculados no backend: RSI 14, MACD 12/26/9, Bollinger 20/2 e EMAs 9/21.
- Score técnico transparente de -7 a +7, com os motivos de cada leitura.
- Monitor automático que registra sinais **simulados**, liquida após o prazo configurado e calcula winrate.
- Alertas opcionais no Telegram.
- Login próprio, senha com PBKDF2 e token assinado. Nenhuma credencial de corretora é pedida.
- Somente biblioteca padrão do Python: não há dependências para instalar.

## O que ele não faz

Não conecta em corretora, não guarda senha de corretora e não executa ordens reais. É uma ferramenta de estudo e validação de estratégia.

## Rodar localmente

```bash
python app.py
```

Abra `http://localhost:8000`, crie a conta e clique em **Analisar agora**.

Variáveis opcionais: `PORT`, `DB_PATH` e `APP_SECRET`.

## Deploy no Render

1. Suba esta pasta para um repositório GitHub.
2. No Render, crie um **Web Service** a partir do repositório. O `render.yaml` já define build, start, segredo e disco persistente para o SQLite.
3. Sem disco persistente, usuários, configurações e histórico somem a cada deploy/reinício.

## Testes

```bash
python -m unittest discover -s tests -v
```

## Aviso

Cotações públicas podem atrasar ou divergir das de uma corretora. Resultados simulados não garantem desempenho futuro e isto não é recomendação de investimento.
