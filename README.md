# 🤖 IQ Option Bot — Versão Web

Bot de sinais para IQ Option com dashboard web, análise técnica (RSI, MACD, Bollinger Bands), Martingale e integração com Telegram.

---

## 🏗️ Arquitetura

```
frontend/         → GitHub Pages (HTML/CSS/JS puro)
backend/          → Render.com ou Railway (Python + FastAPI)
```

---

## 🚀 Como hospedar — Passo a Passo

### 1. Fork e clone este repositório

```bash
git clone https://github.com/SEU_USUARIO/iqbot.git
cd iqbot
```

---

### 2. Deploy do Back-end no Render.com (GRÁTIS)

1. Crie conta em [render.com](https://render.com)
2. Clique em **New → Web Service**
3. Conecte seu repositório GitHub
4. Configure assim:
   - **Root Directory:** `backend`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
5. Em **Environment Variables**, adicione:
   - `JWT_SECRET` → uma senha forte aleatória (ex: `openssl rand -hex 32`)
6. Clique em **Create Web Service**
7. Anote a URL gerada: `https://iqbot-xxxx.onrender.com`

---

### 3. Deploy do Front-end no GitHub Pages (GRÁTIS)

1. Vá em **Settings → Pages** no seu repositório
2. Source: **Deploy from a branch**
3. Branch: `main` | Folder: `/frontend`
4. Clique em **Save**
5. Seu frontend estará em: `https://SEU_USUARIO.github.io/iqbot/`

---

### 4. Conectar Frontend → Backend

1. Acesse seu GitHub Pages
2. Na barra amarela do topo, cole a URL do Render:
   `https://iqbot-xxxx.onrender.com`
3. Clique em **SALVAR**
4. Pronto! Crie sua conta e configure o bot.

---

## ⚙️ Configuração do Bot

Após logar, vá em **Configurações** e preencha:

| Campo | Onde encontrar |
|-------|---------------|
| Telegram Token | [@BotFather](https://t.me/BotFather) no Telegram |
| Chat ID | [@userinfobot](https://t.me/userinfobot) no Telegram |
| Email IQ Option | Login da sua conta IQ Option |
| Senha IQ Option | Senha da sua conta IQ Option |

---

## 🔧 Ativar Lógica Real de Trading

O arquivo `backend/routers/bot.py` contém a lógica do bot com comentários indicando onde plugar o código original.

Descomente o bloco `# --- CONEXÃO IQ OPTION ---` em `_bot_worker()` para conectar de verdade:

```python
from iqoptionapi.stable_api import IQ_Option
iq = IQ_Option(config['broker']['email'], config['broker']['password'])
check, reason = iq.connect()
```

A lógica de análise técnica do `IQOptionBotCore` original pode ser portada diretamente para dentro do `while _bot_running.get(user_id, False):`.

---

## 📁 Estrutura do Projeto

```
iqbot/
├── frontend/
│   └── index.html          ← Dashboard web (GitHub Pages)
│
└── backend/
    ├── main.py             ← FastAPI app
    ├── requirements.txt
    ├── core/
    │   ├── database.py     ← SQLite
    │   └── security.py     ← JWT
    └── routers/
        ├── auth.py         ← Login / Cadastro
        ├── bot.py          ← Start/Stop/Status/Logs
        ├── config.py       ← Configurações
        └── operations.py   ← Histórico e estatísticas
```

---

## 🛡️ Segurança

- Senhas hasheadas com PBKDF2-SHA256 (100k iterações)
- Autenticação via JWT com expiração de 24h
- Credenciais do broker armazenadas no servidor (não no browser)
- Em produção, troque `JWT_SECRET` por uma chave forte e defina `allow_origins` com a URL do seu GitHub Pages

---

## ⚠️ Aviso Legal

Este bot é para fins educacionais. Opções binárias envolvem risco de perda. Use com responsabilidade e gerenciamento de risco adequado.
