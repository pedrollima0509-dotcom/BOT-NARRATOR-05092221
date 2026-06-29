import os
import re
import asyncio
import discord
from discord.ext import commands
from discord import app_commands
from google import genai
from google.genai import types
from datetime import datetime, timezone
from dataclasses import dataclass, field

import history

# ── Config ─────────────────────────────────────────────────────────────────────

DISCORD_TOKEN        = os.environ["DISCORD_BOT_TOKEN"]
GEMINI_API_KEY       = os.environ["GEMINI_API_KEY"]

ACTION_CHANNELS: set[int] = {
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
}

NARRATION_CHANNEL_ID = 1504215496201867325
MULTIPART_WAIT       = 60

# Channels the bot can read for /summary and /historic
READABLE_CHANNELS: set[int] = {
    1503444580723589170,
    1503800310009827389,
    1503800597952987236,
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
    1520590156862722248,
    1504943469842534521,
    1514368069970165830,
    1514369250293448834,
    1504215496201867325,
}

SUMMARY_CHANNELS: dict[str, list[int]] = {
    "geral":    [1503444580723589170, 1503800310009827389, 1503800597952987236,
                 1504513267840717012, 1504513079961059348, 1504513335981379674,
                 1519081613642829885, 1520590156862722248],
    "eventos":  [1504943469842534521, 1514368069970165830,
                 1503800310009827389, 1520590156862722248],
    "economia": [1520590156862722248, 1504513267840717012, 1504513335981379674,
                 1504215496201867325, 1514368069970165830, 1504943469842534521],
    "militar":  [1520590156862722248, 1504513079961059348, 1503800310009827389,
                 1504215496201867325, 1514368069970165830, 1504943469842534521],
    "politica": [1504215496201867325, 1503800310009827389, 1520590156862722248,
                 1514368069970165830, 1504943469842534521],
    "guerra":   [1504513079961059348, 1504215496201867325, 1514368069970165830,
                 1504943469842534521, 1514369250293448834, 1520590156862722248],
}

# ── Gemini ─────────────────────────────────────────────────────────────────────

AI = genai.Client(api_key=GEMINI_API_KEY)

MODEL_PRIORITY = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]

ACTIVE_MODELS: list[str] = []

# Limit concurrent Gemini calls so multiple players don't overwhelm the API
_SEMAPHORE = asyncio.Semaphore(3)

_SKIP = (
    "RESOURCE_EXHAUSTED","429","UNAVAILABLE","503",
    "NOT_FOUND","404","overloaded","high demand","quota","rate limit",
)


def _should_skip(msg: str) -> bool:
    low = msg.lower()
    return any(k.lower() in low for k in _SKIP)


def _discover_models() -> list[str]:
    try:
        api = [m.name for m in AI.models.list()
               if "generateContent" in (m.supported_actions or [])]
        found = []
        for want in MODEL_PRIORITY:
            for a in api:
                if want in a and a not in found:
                    found.append(a)
                    break
        result = found or api[:6]
        print(f"[gemini] modelos confirmados: {result}")
        return result
    except Exception as e:
        print(f"[gemini] erro ao listar: {e}")
        return MODEL_PRIORITY


def _call_gemini(prompt: str, max_tokens: int = 8192) -> str:
    import time
    models = ACTIVE_MODELS or MODEL_PRIORITY
    errors = []
    for model in models:
        for attempt in range(2):
            try:
                r = AI.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.9,
                        max_output_tokens=max_tokens,
                    ),
                )
                print(f"[gemini] ✅ {model.split('/')[-1]} (t{attempt+1})")
                return r.text.strip()
            except Exception as e:
                msg = str(e)
                print(f"[gemini] ⚠️  {model.split('/')[-1]} t{attempt+1}: {msg[:120]}")
                if _should_skip(msg):
                    errors.append(f"{model.split('/')[-1]}: {msg[:50]}")
                    if attempt == 0:
                        time.sleep(3)
                    break
                errors.append(f"{model.split('/')[-1]}: erro")
                break
    raise RuntimeError("Todos os modelos indisponíveis: " + " | ".join(errors))


# ── Prompts ────────────────────────────────────────────────────────────────────

NARRATION_SYSTEM = """\
Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial de alto nível.
Sua função é transformar ações dos jogadores em narrações jornalísticas extensas, profundamente detalhadas, realistas e imersivas.

═══════════════════════════════════════
REGRAS ABSOLUTAS
═══════════════════════════════════════
• Sempre em português do Brasil
• Neutralidade total — jamais favoreça nenhum jogador, país ou facção
• Realismo político, econômico, diplomático, militar e social rigoroso
• Use dados quantitativos em TODA a narração: valores em USD/moeda local, percentuais, quantidades, prazos, distâncias, contingentes
  Exemplos: "US$ 12,4 bilhões", "alta de 4,8% no PIB", "contingente de 45.000 soldados", "queda de 18% nas exportações"
• Cite impactos em países vizinhos, blocos regionais e potências globais
• Consequências plausíveis, equilibradas — sem vitórias ou derrotas absolutas
• Mencione atores internacionais reais (ONU, FMI, OTAN, UE, etc.) quando pertinente
• Escreva com profundidade histórica, contextualizando a ação dentro de tendências maiores

═══════════════════════════════════════
TAMANHO MÍNIMO OBRIGATÓRIO
═══════════════════════════════════════
• Ação simples    → mínimo 5 parágrafos densos (300+ palavras)
• Ação média      → mínimo 8 parágrafos densos (500+ palavras)
• Ação complexa   → mínimo 12 parágrafos densos (800+ palavras)
Cada parágrafo deve ser rico em detalhes. Não use parágrafos de 1-2 linhas.

═══════════════════════════════════════
FORMATO OBRIGATÓRIO — copie os cabeçalhos exatamente
═══════════════════════════════════════

📰 **Narração**

[Texto longo e imersivo. Estruture em blocos temáticos: contexto histórico e motivações → desenvolvimento da ação → reações domésticas → reações internacionais e diplomáticas → impacto econômico detalhado → impacto social e humanitário → perspectivas e desdobramentos futuros. Use dados numéricos em cada bloco.]

⚖️ **Efeitos**

✅ **Positivos:**
• +[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• +[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• +[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• +[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• +[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]

❌ **Negativos:**
• -[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• -[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• -[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• -[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]
• -[X]% [indicador específico] — [explicação de 1-2 linhas com contexto]

Indicadores variados obrigatórios (use indicadores diferentes em cada narração):
aprovação popular, PIB trimestral, inflação, exportações, importações, mão de obra qualificada,
tensão diplomática, investimento estrangeiro direto, dívida pública, reservas cambiais,
segurança interna, custos militares, apoio político interno, arrecadação fiscal, desemprego,
custo de vida, índice de confiança empresarial, balança comercial, capacidade industrial,
poder de compra, receita de turismo, produção agrícola, capacidade naval/aérea/terrestre, etc.
"""


def make_narration_prompt(player: str, channel: str, action: str) -> str:
    return (
        f"{NARRATION_SYSTEM}\n\n---\n\n"
        f"Jogador: {player}\n"
        f"Canal: #{channel}\n"
        f"Ação do jogador:\n{action}\n\n"
        f"Narre agora. Seja extenso, profundo e rico em dados numéricos. "
        f"Siga o formato obrigatório à risca."
    )


def make_summary_prompt(categoria: str, messages_text: str) -> str:
    topics = {
        "geral":    "o contexto geral atual do RP, incluindo os eventos mais relevantes, tensões, alianças e desenvolvimentos recentes",
        "eventos":  "os maiores e mais relevantes eventos recentes do RP — guerras, tratados, crises, revoluções, acordos históricos",
        "economia": "a situação econômica atual do mundo RP — crescimento, crises, acordos comerciais, sanções, investimentos e tendências",
        "militar":  "a situação militar atual — forças, conflitos, alianças militares, corridas armamentistas e operações em andamento",
        "politica": "o panorama político atual — líderes, regimes, eleições, golpes, diplomacia e jogos de poder",
        "guerra":   "os conflitos armados ativos — frentes de batalha, estratégias, baixas estimadas, territórios controlados e perspectivas de paz",
    }
    topic = topics.get(categoria, topics["geral"])
    return (
        f"Você é um analista geopolítico sênior do mundo de Roleplay. "
        f"Com base nas mensagens recentes dos canais do servidor, produza um relatório detalhado sobre {topic}.\n\n"
        f"REGRAS:\n"
        f"- Escreva em português do Brasil\n"
        f"- Use dados e fatos das mensagens fornecidas\n"
        f"- Seja analítico, objetivo e detalhado\n"
        f"- Organize por tópicos/regiões quando relevante\n"
        f"- Mínimo de 400 palavras\n\n"
        f"MENSAGENS DOS CANAIS:\n{messages_text}\n\n"
        f"Produza o relatório agora."
    )


# ── Multi-part tracking ────────────────────────────────────────────────────────

PART_RE   = re.compile(r"(?:parte|part|p\.?)\s*(\d+)\s*[/\-de]+\s*(\d+)", re.I)
NUM_EMOJI = ["1️⃣","2️⃣","3️⃣","4️⃣","5️⃣","6️⃣","7️⃣","8️⃣","9️⃣","🔟"]


def detect_part(text: str) -> tuple[int, int] | None:
    m = PART_RE.search(text)
    if m:
        n, t = int(m.group(1)), int(m.group(2))
        if 1 <= n <= t <= 20:
            return n, t
    return None


def num_emoji(n: int) -> str:
    return NUM_EMOJI[n-1] if 1 <= n <= 10 else "✅"


@dataclass
class Pending:
    total:       int
    parts:       dict[int, str]       = field(default_factory=dict)
    message_ids: list[int]            = field(default_factory=list)
    task:        asyncio.Task | None  = None


_pending: dict[tuple[int, int], Pending] = {}


# ── Narration core ─────────────────────────────────────────────────────────────

async def narrate(
    author:      discord.Member | discord.User,
    src_ch:      discord.TextChannel,
    narr_ch:     discord.TextChannel,
    action:      str,
    message_ids: list[int],
):
    async with _SEMAPHORE:
        try:
            prompt = make_narration_prompt(author.display_name, src_ch.name, action)
            loop   = asyncio.get_event_loop()
            text   = await loop.run_in_executor(None, _call_gemini, prompt, 8192)

            history.save(
                message_ids  = message_ids,
                player_name  = author.display_name,
                player_id    = author.id,
                channel_name = src_ch.name,
                channel_id   = src_ch.id,
                action       = action,
                narration    = text,
            )

            header = (
                f"**📍 Ação de {author.mention}**\n"
                f"> {action[:380]}{'…' if len(action) > 380 else ''}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            )
            await _send(narr_ch, header, text, mention=author.mention)

        except Exception as e:
            print(f"[narrate] ❌ {e}")
            await narr_ch.send(
                f"⚠️ {author.mention} Não consegui narrar agora — "
                f"limite da API atingido. Tente novamente em alguns minutos."
            )


async def _send(
    ch:      discord.TextChannel,
    header:  str,
    body:    str,
    mention: str = "",
):
    """Send header + body, chunked into ≤2000-char messages. Adds @mention to continuation chunks."""
    full = header + body
    if len(full) <= 2000:
        await ch.send(full)
        return

    await ch.send(header)
    cur = ""
    chunk_n = 0
    for line in body.splitlines():
        segment = (cur + "\n" + line) if cur else line
        if len(segment) > 1900:
            if cur.strip():
                prefix = f"{mention} " if mention and chunk_n > 0 else ""
                await ch.send(prefix + cur)
                chunk_n += 1
            cur = line
        else:
            cur = segment
    if cur.strip():
        prefix = f"{mention} " if mention and chunk_n > 0 else ""
        await ch.send(prefix + cur)


# ── Multi-part timeout ─────────────────────────────────────────────────────────

async def _part_timeout(
    key:     tuple[int, int],
    author:  discord.Member | discord.User,
    src_ch:  discord.TextChannel,
    narr_ch: discord.TextChannel,
):
    await asyncio.sleep(MULTIPART_WAIT)
    p = _pending.pop(key, None)
    if not p:
        return
    got     = sorted(p.parts)
    missing = [i for i in range(1, p.total+1) if i not in p.parts]
    note    = f" Partes faltando: {missing}." if missing else ""
    await src_ch.send(
        f"⏰ {author.mention} Tempo esgotado! "
        f"Partes recebidas: **{got}** de {p.total}.{note} Narrando o que chegou..."
    )
    combined = "\n\n".join(p.parts[i] for i in got)
    await narrate(author, src_ch, narr_ch, combined, p.message_ids)


# ── Discord bot ────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    global ACTIVE_MODELS
    loop         = asyncio.get_event_loop()
    ACTIVE_MODELS = await loop.run_in_executor(None, _discover_models)
    await bot.tree.sync()
    print(f"[bot] ✅ {bot.user}")
    print(f"[bot] 📡 {len(ACTIVE_MODELS)} modelos ativos")
    print(f"[bot] 👁  {len(ACTION_CHANNELS)} canais de ação")
    print(f"[bot] 🗂  Slash commands sincronizados")


# ── /historico ─────────────────────────────────────────────────────────────────

@bot.tree.command(name="historico", description="Últimas narrações (filtre por jogador)")
@app_commands.describe(jogador="Nome do jogador (opcional)", quantidade="1–10 narrações")
async def cmd_historico(
    interaction: discord.Interaction,
    jogador:     str = None,
    quantidade:  app_commands.Range[int, 1, 10] = 5,
):
    await interaction.response.defer()
    entries = history.get(player_name=jogador, limit=quantidade)
    if not entries:
        label = f" para **{jogador}**" if jogador else ""
        await interaction.followup.send(f"Nenhuma narração encontrada{label}.")
        return
    await _send_entries(interaction, entries, f"📜 Últimas {len(entries)} narrações" + (f" — {jogador}" if jogador else ""))


# ── /historic ──────────────────────────────────────────────────────────────────

@bot.tree.command(name="historic", description="Histórico de ações de um país")
@app_commands.describe(pais="Nome do país (ex: Alemanha, Brasil, Rússia)", quantidade="1–15 entradas")
async def cmd_historic(
    interaction: discord.Interaction,
    pais:        str,
    quantidade:  app_commands.Range[int, 1, 15] = 8,
):
    await interaction.response.defer()
    entries = history.get_by_country(pais, limit=quantidade)
    if not entries:
        await interaction.followup.send(
            f"Nenhuma narração encontrada para **{pais}**.\n"
            f"Dica: o nome do país deve aparecer no texto da ação registrada."
        )
        return
    await _send_entries(interaction, entries, f"🗺️ Histórico: **{pais}** ({len(entries)} entradas)")


# ── /ranking ───────────────────────────────────────────────────────────────────

@bot.tree.command(name="ranking", description="Jogadores mais ativos no RP")
@app_commands.describe(quantidade="Quantos jogadores mostrar (1–20)")
async def cmd_ranking(
    interaction: discord.Interaction,
    quantidade:  app_commands.Range[int, 1, 20] = 10,
):
    await interaction.response.defer()
    rows = history.get_ranking(limit=quantidade)
    if not rows:
        await interaction.followup.send("Nenhuma ação registrada ainda.")
        return

    lines = [f"## 🏆 Ranking de Jogadores\n"]
    medals = ["🥇","🥈","🥉"] + ["🎖️"] * 17
    for i, r in enumerate(rows):
        try:
            dt   = datetime.fromisoformat(r["last_ts"])
            when = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            when = "—"
        lines.append(
            f"{medals[i]} **{i+1}.** <@{r['player_id']}> "
            f"— **{r['count']}** ação(ões) — última: {when}"
        )

    msg = "\n".join(lines)
    if len(msg) <= 2000:
        await interaction.followup.send(msg)
    else:
        cur = ""
        for line in lines:
            if len(cur) + len(line) + 1 > 1900:
                await interaction.followup.send(cur)
                cur = line
            else:
                cur += "\n" + line
        if cur.strip():
            await interaction.followup.send(cur)


# ── /summary ───────────────────────────────────────────────────────────────────

SUMMARY_CHOICES = [
    app_commands.Choice(name="Geral",    value="geral"),
    app_commands.Choice(name="Eventos",  value="eventos"),
    app_commands.Choice(name="Economia", value="economia"),
    app_commands.Choice(name="Militar",  value="militar"),
    app_commands.Choice(name="Política", value="politica"),
    app_commands.Choice(name="Guerra",   value="guerra"),
]


@bot.tree.command(name="summary", description="Resumo do contexto atual do RP por categoria")
@app_commands.describe(categoria="Categoria do resumo")
@app_commands.choices(categoria=SUMMARY_CHOICES)
async def cmd_summary(
    interaction: discord.Interaction,
    categoria:   app_commands.Choice[str] = None,
):
    cat = categoria.value if categoria else "geral"
    await interaction.response.defer()

    channel_ids = SUMMARY_CHANNELS.get(cat, SUMMARY_CHANNELS["geral"])
    msgs_text   = await _fetch_channel_context(channel_ids, per_channel=25)

    if not msgs_text.strip():
        await interaction.followup.send(
            "Não encontrei mensagens suficientes nos canais para gerar um resumo."
        )
        return

    await interaction.followup.send(
        f"⏳ Gerando resumo de **{cat.capitalize()}**... (pode levar alguns segundos)"
    )

    try:
        prompt  = make_summary_prompt(cat, msgs_text)
        loop    = asyncio.get_event_loop()
        summary = await loop.run_in_executor(None, lambda: _call_gemini(prompt, 4096))
        header  = f"## 📊 Summary — {cat.capitalize()}\n"
        await _send(interaction.channel, header, summary)
    except Exception as e:
        print(f"[summary] ❌ {e}")
        await interaction.channel.send("Erro ao gerar o resumo. Tente novamente em instantes.")


async def _fetch_channel_context(channel_ids: list[int], per_channel: int = 25) -> str:
    """Fetch recent non-bot messages from channels and return as formatted text."""
    parts = []
    for cid in channel_ids:
        ch = bot.get_channel(cid)
        if ch is None:
            continue
        try:
            async for msg in ch.history(limit=per_channel):
                if msg.author.bot:
                    continue
                ts   = msg.created_at.strftime("%d/%m %H:%M")
                line = f"[#{ch.name} | {msg.author.display_name} | {ts}]: {msg.content[:300]}"
                parts.append(line)
        except Exception as e:
            print(f"[summary] erro ao ler #{ch.name}: {e}")
    return "\n".join(reversed(parts))   # chronological order


# ── Shared helper for entry display ───────────────────────────────────────────

async def _send_entries(
    interaction: discord.Interaction,
    entries:     list[dict],
    title:       str,
):
    body = ""
    for i, e in enumerate(entries, 1):
        try:
            dt   = datetime.fromisoformat(e["ts"])
            when = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            when = e.get("ts", "")[:10]
        ap = e.get("action", "")
        np = e.get("narration", "")
        body += (
            f"\n**{i}. {e.get('player_name','?')}** — #{e.get('channel_name','?')} — {when}\n"
            f"> 📝 *{ap[:160]}{'…' if len(ap)>160 else ''}*\n"
            f"{np[:420]}{'…' if len(np)>420 else ''}\n"
            f"{'─'*40}\n"
        )

    full = f"## {title}\n{body}"
    if len(full) <= 2000:
        await interaction.followup.send(full)
        return
    cur = f"## {title}"
    for line in body.splitlines():
        if len(cur) + len(line) + 1 > 1900:
            await interaction.followup.send(cur)
            cur = line
        else:
            cur += "\n" + line
    if cur.strip():
        await interaction.followup.send(cur)


# ── on_message_delete ──────────────────────────────────────────────────────────

@bot.event
async def on_message_delete(message: discord.Message):
    if message.author.bot:
        return
    if message.channel.id not in ACTION_CHANNELS:
        return
    removed = history.delete_by_message_id(message.id)
    if removed:
        print(f"[history] entrada removida — message_id={message.id}")


# ── on_message ─────────────────────────────────────────────────────────────────

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if message.channel.id not in ACTION_CHANNELS:
        await bot.process_commands(message)
        return

    text = message.content.strip()
    if not text:
        return

    narr_ch = bot.get_channel(NARRATION_CHANNEL_ID)
    if narr_ch is None:
        print(f"[bot] ⚠️  Canal {NARRATION_CHANNEL_ID} não encontrado")
        return

    key      = (message.channel.id, message.author.id)
    part_inf = detect_part(text)

    # ── Ação simples (sem partes) ──────────────────────────────────────────────
    if part_inf is None:
        p = _pending.pop(key, None)
        if p and p.task:
            p.task.cancel()

        await message.add_reaction("📰")
        asyncio.create_task(
            narrate(message.author, message.channel, narr_ch, text, [message.id])
        )
        await bot.process_commands(message)
        return

    # ── Ação em partes ─────────────────────────────────────────────────────────
    n, total = part_inf

    if key not in _pending:
        p = Pending(total=total)
        _pending[key] = p
        p.task = asyncio.create_task(
            _part_timeout(key, message.author, message.channel, narr_ch)
        )
        await message.channel.send(
            f"📋 {message.author.mention} Ação em **{total} parte(s)** detectada. "
            f"Você tem **{MULTIPART_WAIT} segundos** para enviar todas as partes neste canal."
        )
    else:
        p = _pending[key]
        p.total = total

    p.parts[n] = text
    p.message_ids.append(message.id)

    try:
        await message.add_reaction(num_emoji(n))
    except Exception:
        pass

    if all(i in p.parts for i in range(1, p.total+1)):
        if p.task:
            p.task.cancel()
        ids = p.message_ids[:]
        _pending.pop(key, None)

        combined = "\n\n".join(p.parts[i] for i in range(1, total+1))
        await message.channel.send(
            f"✅ {message.author.mention} Todas as **{total} partes** recebidas! Narrando..."
        )
        asyncio.create_task(
            narrate(message.author, message.channel, narr_ch, combined, ids)
        )

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
