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

# ── Config ────────────────────────────────────────────────────────────────────

DISCORD_TOKEN   = os.environ["DISCORD_BOT_TOKEN"]
GEMINI_API_KEY  = os.environ["GEMINI_API_KEY"]

ACTION_CHANNELS = {
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
}
NARRATION_CHANNEL_ID = 1504215496201867325
MULTIPART_WAIT       = 60   # seconds to collect parts

# ── Gemini ────────────────────────────────────────────────────────────────────

AI = genai.Client(api_key=GEMINI_API_KEY)

# Ordered from lightest → most capable; bot tries each until one succeeds
MODEL_PRIORITY = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]


def _discover_models() -> list[str]:
    """Match MODEL_PRIORITY against what the API actually lists."""
    try:
        api_names = [
            m.name for m in AI.models.list()
            if "generateContent" in (m.supported_actions or [])
        ]
        found = []
        for want in MODEL_PRIORITY:
            for api in api_names:
                if want in api and api not in found:
                    found.append(api)
                    break
        return found or api_names[:6]
    except Exception as e:
        print(f"[gemini] erro ao listar modelos: {e}")
        return MODEL_PRIORITY


ACTIVE_MODELS: list[str] = []   # filled on_ready


_SKIP_ERRORS = (
    "RESOURCE_EXHAUSTED", "429",
    "UNAVAILABLE", "503",
    "NOT_FOUND", "404",
    "overloaded", "high demand",
    "quota", "rate limit",
)


def _should_skip(msg: str) -> bool:
    low = msg.lower()
    return any(k.lower() in low for k in _SKIP_ERRORS)


def _generate(prompt: str) -> str:
    """Tries each active model in order; skips on quota/unavailable/404 errors."""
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
                        max_output_tokens=8192,
                    ),
                )
                print(f"[gemini] ✅ {model} (t{attempt+1})")
                return r.text.strip()

            except Exception as e:
                msg = str(e)
                print(f"[gemini] ⚠️  {model} t{attempt+1}: {msg[:150]}")

                if _should_skip(msg):
                    errors.append(f"{model.split('/')[-1]}: {msg[:60]}")
                    if attempt == 0:
                        time.sleep(3)   # brief pause before trying next
                    break               # skip to next model

                # Unknown error — still try the next model instead of crashing
                errors.append(f"{model.split('/')[-1]}: erro inesperado")
                break

    raise RuntimeError("Todos os modelos indisponíveis: " + " | ".join(errors))


# ── Prompt ────────────────────────────────────────────────────────────────────

SYSTEM = """\
Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial.
Transforme as ações dos jogadores em narrações jornalísticas extensas, detalhadas, realistas e imersivas.

REGRAS:
- Sempre em português do Brasil
- Total neutralidade — nunca favoreça jogador ou país
- Realismo político, econômico e diplomático rigoroso
- TAMANHO MÍNIMO obrigatório:
    Ação simples  → 4 parágrafos densos
    Ação média    → 6–8 parágrafos densos
    Ação complexa → 10+ parágrafos altamente detalhados
- Estilo de agência internacional (Reuters, AP, Le Monde Diplomatique)
- Use SEMPRE dados quantitativos reais: valores em USD, %, quantidades, prazos
    Ex: "US$ 4,2 bilhões", "crescimento de 3,7% no PIB", "12.000 soldados"
- Cite impactos em países vizinhos e blocos regionais quando relevante
- Consequências plausíveis e equilibradas — sem exageros
- Nunca inclua texto fora do formato abaixo

FORMATO OBRIGATÓRIO (copie os cabeçalhos exatamente):

📰 **Narração**

[Texto longo e imersivo. Contexto histórico, motivações políticas, reações diplomáticas, impacto na população, análise econômica, perspectivas futuras. Rico em dados numéricos.]

⚖️ **Efeitos**

✅ Positivos:
• +[X]% [indicador] — [explicação breve]
• +[X]% [indicador] — [explicação breve]
• +[X]% [indicador] — [explicação breve]

❌ Negativos:
• -[X]% [indicador] — [explicação breve]
• -[X]% [indicador] — [explicação breve]
• -[X]% [indicador] — [explicação breve]

(Indicadores: aprovação popular, PIB, inflação, exportações, mão de obra, tensão diplomática,
investimento estrangeiro, dívida pública, reservas cambiais, segurança interna,
custos militares, apoio político, arrecadação fiscal, desemprego, custo de vida, etc.)
"""


def make_prompt(player: str, channel: str, action: str) -> str:
    return (
        f"{SYSTEM}\n\n---\n\n"
        f"Jogador: {player}\n"
        f"Canal: #{channel}\n"
        f"Ação:\n{action}\n\n"
        f"Narre agora. Seja extenso, rico em dados numéricos e siga o formato obrigatório."
    )


# ── Multi-part helpers ────────────────────────────────────────────────────────

PART_RE = re.compile(r"(?:parte|part|p\.?)\s*(\d+)\s*[/\-de]+\s*(\d+)", re.I)
NUM_EMOJI = ["1️⃣","2️⃣","3️⃣","4️⃣","5️⃣","6️⃣","7️⃣","8️⃣","9️⃣","🔟"]


def detect_part(text: str) -> tuple[int,int] | None:
    m = PART_RE.search(text)
    if m:
        n, total = int(m.group(1)), int(m.group(2))
        if 1 <= n <= total <= 20:
            return n, total
    return None


def num_emoji(n: int) -> str:
    return NUM_EMOJI[n-1] if 1 <= n <= 10 else "✅"


@dataclass
class Pending:
    total: int
    parts: dict[int, str] = field(default_factory=dict)
    task: asyncio.Task | None = None


_pending: dict[tuple[int,int], Pending] = {}   # (channel_id, user_id) → Pending


# ── Narration dispatcher ──────────────────────────────────────────────────────

async def narrate(
    author:   discord.Member | discord.User,
    src_ch:   discord.TextChannel,
    narr_ch:  discord.TextChannel,
    action:   str,
):
    try:
        prompt = make_prompt(author.display_name, src_ch.name, action)
        loop   = asyncio.get_event_loop()
        text   = await loop.run_in_executor(None, _generate, prompt)

        history.save(
            player_name  = author.display_name,
            player_id    = author.id,
            channel_name = src_ch.name,
            channel_id   = src_ch.id,
            action       = action,
            narration    = text,
        )

        header = (
            f"**📍 Ação de {author.mention}**\n"
            f"> {action[:350]}{'…' if len(action)>350 else ''}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        await _send(narr_ch, header, text)

    except Exception as e:
        print(f"[narrate] ❌ {e}")
        await narr_ch.send(
            f"⚠️ {author.mention} Não consegui narrar agora — limite da API atingido. "
            f"Tente novamente em alguns minutos."
        )


async def _send(ch: discord.TextChannel, header: str, body: str):
    full = header + body
    if len(full) <= 2000:
        await ch.send(full)
        return
    await ch.send(header)
    cur = ""
    for line in body.splitlines():
        if len(cur) + len(line) + 1 > 1900:
            if cur.strip():
                await ch.send(cur)
            cur = line
        else:
            cur = (cur + "\n" + line) if cur else line
    if cur.strip():
        await ch.send(cur)


# ── Timeout for multi-part ────────────────────────────────────────────────────

async def _part_timeout(
    key:     tuple[int,int],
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
    note    = f" Partes ausentes: {missing}." if missing else ""
    await src_ch.send(
        f"⏰ {author.mention} Tempo esgotado! "
        f"Recebi as partes {got} de {p.total}.{note} Narrando o que chegou..."
    )
    combined = "\n\n".join(p.parts[i] for i in got)
    await narrate(author, src_ch, narr_ch, combined)


# ── Bot ───────────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    global ACTIVE_MODELS
    loop = asyncio.get_event_loop()
    ACTIVE_MODELS = await loop.run_in_executor(None, _discover_models)
    await bot.tree.sync()
    print(f"[bot] ✅ Logado como {bot.user}")
    print(f"[bot] 📡 Modelos: {ACTIVE_MODELS}")
    print(f"[bot] 👁  {len(ACTION_CHANNELS)} canais monitorados")
    print(f"[bot] 🗂  Slash commands sincronizados")


# ── /historico ────────────────────────────────────────────────────────────────

@bot.tree.command(name="historico", description="Últimas narrações do RP")
@app_commands.describe(
    jogador="Nome do jogador (opcional)",
    quantidade="Quantas narrações mostrar (1–10)",
)
async def cmd_historico(
    interaction: discord.Interaction,
    jogador: str = None,
    quantidade: app_commands.Range[int, 1, 10] = 5,
):
    await interaction.response.defer()
    entries = history.get(player_name=jogador, limit=quantidade)

    if not entries:
        label = f" para **{jogador}**" if jogador else ""
        await interaction.followup.send(f"Nenhuma narração encontrada{label}.")
        return

    header = f"## 📜 Últimas {len(entries)} narração(ões)"
    if jogador:
        header += f" — **{jogador}**"

    body = ""
    for i, e in enumerate(entries, 1):
        try:
            dt = datetime.fromisoformat(e["ts"])
            when = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            when = e.get("ts", "")[:10]

        ap = e.get("action", "")
        np = e.get("narration", "")
        body += (
            f"\n**{i}. {e.get('player_name','?')}** — #{e.get('channel_name','?')} — {when}\n"
            f"> 📝 *{ap[:140]}{'…' if len(ap)>140 else ''}*\n"
            f"{np[:380]}{'…' if len(np)>380 else ''}\n"
            f"{'─'*38}\n"
        )

    msg = header + body
    if len(msg) <= 2000:
        await interaction.followup.send(msg)
    else:
        cur = header
        for line in body.splitlines():
            if len(cur) + len(line) + 1 > 1900:
                await interaction.followup.send(cur)
                cur = line
            else:
                cur += "\n" + line
        if cur.strip():
            await interaction.followup.send(cur)


# ── on_message ────────────────────────────────────────────────────────────────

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
        print(f"[bot] ⚠️  Canal de narração {NARRATION_CHANNEL_ID} não encontrado")
        return

    key      = (message.channel.id, message.author.id)
    part_inf = detect_part(text)

    # ── Ação normal (sem partes) ──────────────────────────────────────────────
    if part_inf is None:
        p = _pending.pop(key, None)
        if p and p.task:
            p.task.cancel()
        await message.add_reaction("📰")
        async with message.channel.typing():
            await narrate(message.author, message.channel, narr_ch, text)
        await bot.process_commands(message)
        return

    # ── Ação em partes ────────────────────────────────────────────────────────
    n, total = part_inf

    if key not in _pending:
        p = Pending(total=total)
        _pending[key] = p
        p.task = asyncio.create_task(
            _part_timeout(key, message.author, message.channel, narr_ch)
        )
        await message.channel.send(
            f"📋 {message.author.mention} Ação em **{total} parte(s)** detectada. "
            f"Você tem **{MULTIPART_WAIT} segundos** para enviar todas as partes aqui."
        )
    else:
        p = _pending[key]
        p.total = total

    p.parts[n] = text

    try:
        await message.add_reaction(num_emoji(n))
    except Exception:
        pass

    # Todas as partes recebidas?
    if all(i in p.parts for i in range(1, p.total+1)):
        if p.task:
            p.task.cancel()
        _pending.pop(key, None)

        combined = "\n\n".join(p.parts[i] for i in range(1, total+1))
        await message.channel.send(
            f"✅ {message.author.mention} Todas as **{total} partes** recebidas! Narrando..."
        )
        async with message.channel.typing():
            await narrate(message.author, message.channel, narr_ch, combined)

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
