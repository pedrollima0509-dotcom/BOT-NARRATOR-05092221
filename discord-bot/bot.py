import os
import re
import asyncio
import discord
from google import genai
from google.genai import types
from google.genai.errors import ClientError
from discord.ext import commands
from discord import app_commands
from datetime import datetime, timezone
from dataclasses import dataclass, field

import history as hist

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

ACTION_CHANNELS = {
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
}

NARRATION_CHANNEL_ID = 1504215496201867325
MULTIPART_TIMEOUT = 60

gemini_client = genai.Client(api_key=GEMINI_API_KEY)

# All free-tier candidate models — the bot tries each until one works
CANDIDATE_MODELS = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]

# Populated on startup with models confirmed available by the API
WORKING_MODELS: list[str] = []


# ─── Startup model probe ──────────────────────────────────────────────────────

def probe_models() -> list[str]:
    """Return models from CANDIDATE_MODELS that are actually listed by the API."""
    try:
        available_names = [m.name for m in gemini_client.models.list()
                           if "generateContent" in (m.supported_actions or [])]
        print(f"📋 API lista {len(available_names)} modelos.")
        found = []
        for candidate in CANDIDATE_MODELS:
            for api_name in available_names:
                if candidate in api_name:
                    found.append(api_name)
                    break
        print(f"✅ Modelos candidatos encontrados: {found}")
        return found if found else available_names[:5]
    except Exception as e:
        print(f"⚠️  Erro ao listar modelos: {e}")
        return CANDIDATE_MODELS


# ─── Gemini generation with retry + fallback ─────────────────────────────────

def _call_model(model: str, prompt: str) -> str:
    response = gemini_client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.88,
            max_output_tokens=8192,
        ),
    )
    return response.text.strip()


async def generate_narration(prompt: str) -> str:
    """Try each WORKING_MODEL; on quota error wait 15s then retry; skip 404s."""
    models = WORKING_MODELS or CANDIDATE_MODELS
    loop = asyncio.get_event_loop()
    last_error = "sem modelos disponíveis"

    for model in models:
        for attempt in range(2):          # up to 2 attempts per model
            try:
                text = await loop.run_in_executor(None, _call_model, model, prompt)
                print(f"✅ Narrado com {model} (tentativa {attempt + 1})")
                return text
            except ClientError as e:
                err = str(e)
                status = getattr(e, "status_code", None) or getattr(e, "code", None)
                print(f"⚠️  {model} tentativa {attempt+1} falhou [{status}]: {err[:120]}")

                if status == 404 or "NOT_FOUND" in err or "not found" in err.lower():
                    last_error = f"{model}: não encontrado"
                    break           # skip this model entirely

                if status == 429 or "RESOURCE_EXHAUSTED" in err:
                    last_error = f"{model}: cota esgotada"
                    if attempt == 0:
                        print(f"   ⏳ Aguardando 20s antes de tentar próximo modelo...")
                        await asyncio.sleep(20)
                    break           # move to next model after waiting
                # unknown error — re-raise
                raise
            except Exception as e:
                print(f"⚠️  {model} erro inesperado: {e}")
                last_error = str(e)
                break

    raise RuntimeError(f"Todos os modelos falharam. Último erro: {last_error}")


# ─── Prompt ───────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial.
Transforme as ações dos jogadores em narrações jornalísticas extensas, detalhadas, realistas e imersivas.

REGRAS OBRIGATÓRIAS:
- Escreva sempre em português do Brasil
- Total neutralidade — nunca favoreça jogador ou país
- Realismo político, econômico e diplomático rigoroso
- TAMANHO MÍNIMO:
  * Ação simples → 4 parágrafos densos
  * Ação média → 6 a 8 parágrafos densos
  * Ação grande/complexa → 10+ parágrafos altamente detalhados
- Estilo de agência internacional (Reuters, AP, Le Monde Diplomatique)
- Use SEMPRE dados quantitativos: valores em USD, percentuais, quantidades, prazos
  Ex: "US$ 4,2 bilhões", "crescimento de 3,7% no PIB", "contingente de 12.000 soldados"
- Cite impactos em países vizinhos, blocos regionais ou potências globais quando relevante
- Consequências plausíveis, equilibradas, com profundidade geopolítica
- Sem exageros — tudo deve ser possível no mundo real

FORMATO OBRIGATÓRIO (use EXATAMENTE estes cabeçalhos):

📰 **Narração**

[Texto imersivo e longo. Inclua contexto histórico, motivações políticas, reações diplomáticas, impacto na população civil, análise econômica e perspectivas futuras. Use dados numéricos ao longo do texto.]

⚖️ **Efeitos**

✅ Positivos:
• +[X]% [indicador] — [explicação breve]
• +[X]% [indicador] — [explicação breve]
• +[X]% [indicador] — [explicação breve]

❌ Negativos:
• -[X]% [indicador] — [explicação breve]
• -[X]% [indicador] — [explicação breve]
• -[X]% [indicador] — [explicação breve]

Indicadores válidos (use variados): aprovação popular, PIB, inflação, exportações, mão de obra, tensão diplomática, investimento estrangeiro, dívida pública, reservas cambiais, segurança interna, custos militares, apoio político, arrecadação fiscal, índice de desemprego, custo de vida."""


def build_prompt(player_name: str, channel_name: str, action: str) -> str:
    return (
        f"{SYSTEM_PROMPT}\n\n---\n\n"
        f"Jogador: {player_name}\n"
        f"Canal: #{channel_name}\n"
        f"Ação:\n{action}\n\n"
        f"Narre seguindo TODAS as regras e o formato. Seja extenso e rico em dados numéricos."
    )


# ─── Multi-part tracking ──────────────────────────────────────────────────────

@dataclass
class PendingAction:
    total_parts: int
    parts: dict[int, str] = field(default_factory=dict)
    timer_task: asyncio.Task | None = None


pending_actions: dict[tuple[int, int], PendingAction] = {}

_PART_RE = re.compile(
    r"(?:parte|part|p\.?)\s*(\d+)\s*[/\-de]+\s*(\d+)",
    re.IGNORECASE,
)

_NUM_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def detect_part(text: str) -> tuple[int, int] | None:
    m = _PART_RE.search(text)
    if m:
        num, total = int(m.group(1)), int(m.group(2))
        if 1 <= num <= total <= 20:
            return num, total
    return None


def part_emoji(n: int) -> str:
    return _NUM_EMOJIS[n - 1] if 1 <= n <= 10 else "✅"


# ─── Core narration sender ────────────────────────────────────────────────────

async def send_narration(
    author: discord.Member | discord.User,
    channel: discord.TextChannel,
    narration_channel: discord.TextChannel,
    action: str,
):
    try:
        prompt = build_prompt(
            player_name=str(author.display_name),
            channel_name=channel.name,
            action=action,
        )
        narration_text = await generate_narration(prompt)

        hist.save_narration(
            player_name=str(author.display_name),
            player_id=author.id,
            channel_name=channel.name,
            channel_id=channel.id,
            action=action,
            narration=narration_text,
        )

        header = (
            f"**📍 Ação de {author.mention}**\n"
            f"> {action[:350]}{'...' if len(action) > 350 else ''}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )

        await _send_chunked(narration_channel, header, narration_text)

    except Exception as e:
        print(f"❌ Erro final ao narrar: {e}")
        await narration_channel.send(
            f"⚠️ {author.mention} Não foi possível gerar a narração agora. "
            f"O limite de requisições da API foi atingido. Tente novamente em alguns minutos."
        )


async def _send_chunked(channel: discord.TextChannel, header: str, body: str):
    full = header + body
    if len(full) <= 2000:
        await channel.send(full)
        return
    await channel.send(header)
    current = ""
    for line in body.split("\n"):
        if len(current) + len(line) + 1 > 1900:
            if current.strip():
                await channel.send(current)
            current = line
        else:
            current = (current + "\n" + line) if current else line
    if current.strip():
        await channel.send(current)


# ─── Multi-part timeout ───────────────────────────────────────────────────────

async def _multipart_timeout(
    key: tuple[int, int],
    author: discord.Member | discord.User,
    action_channel: discord.TextChannel,
    narration_channel: discord.TextChannel,
):
    await asyncio.sleep(MULTIPART_TIMEOUT)
    pending = pending_actions.pop(key, None)
    if pending is None:
        return

    received = sorted(pending.parts.keys())
    missing = [i for i in range(1, pending.total_parts + 1) if i not in pending.parts]
    suffix = f" Partes ausentes: {missing}." if missing else ""

    await action_channel.send(
        f"⏰ {author.mention} Tempo esgotado! "
        f"Recebi as partes **{received}** de {pending.total_parts}.{suffix} "
        f"Narrando com o que chegou..."
    )

    combined = "\n\n".join(pending.parts[i] for i in received)
    await send_narration(author, action_channel, narration_channel, combined)


# ─── Bot setup ────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    global WORKING_MODELS
    loop = asyncio.get_event_loop()
    WORKING_MODELS = await loop.run_in_executor(None, probe_models)
    await bot.tree.sync()
    print(f"✅ Bot conectado: {bot.user} (ID: {bot.user.id})")
    print(f"📡 Modelos ativos: {WORKING_MODELS}")
    print(f"👁️  {len(ACTION_CHANNELS)} canais monitorados")
    print(f"🗂️  Slash commands sincronizados")


# ─── /historico ───────────────────────────────────────────────────────────────

@bot.tree.command(name="historico", description="Últimas narrações do RP (filtre por jogador)")
@app_commands.describe(
    jogador="Nome do jogador para filtrar (opcional)",
    quantidade="Número de narrações (1-10, padrão 5)",
)
async def historico(
    interaction: discord.Interaction,
    jogador: str = None,
    quantidade: app_commands.Range[int, 1, 10] = 5,
):
    await interaction.response.defer()
    entries = hist.get_history(player_name=jogador, limit=quantidade)

    if not entries:
        await interaction.followup.send(
            f"Nenhuma narração encontrada{' para **' + jogador + '**' if jogador else ''}."
        )
        return

    title = f"## 📜 Últimas {len(entries)} narração(ões)"
    if jogador:
        title += f" — **{jogador}**"
    chunks: list[str] = [title + "\n"]

    for i, entry in enumerate(entries, 1):
        try:
            dt = datetime.fromisoformat(entry["timestamp"])
            date_str = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            date_str = entry.get("timestamp", "")[:10]

        action_preview = entry.get("action", "")[:150]
        narr_preview = entry.get("narration", "")[:350]
        block = (
            f"**{i}. {entry.get('player_name','?')}** — #{entry.get('channel_name','?')} — {date_str}\n"
            f"> 📝 *{action_preview}{'...' if len(entry.get('action','')) > 150 else ''}*\n"
            f"{narr_preview}{'...' if len(entry.get('narration','')) > 350 else ''}\n"
            f"{'─' * 38}\n"
        )
        chunks.append(block)

    current = ""
    for chunk in chunks:
        if len(current) + len(chunk) > 1900:
            await interaction.followup.send(current)
            current = chunk
        else:
            current += chunk
    if current.strip():
        await interaction.followup.send(current)


# ─── on_message ───────────────────────────────────────────────────────────────

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if message.channel.id not in ACTION_CHANNELS:
        await bot.process_commands(message)
        return

    action = message.content.strip()
    if not action:
        return

    narration_channel = bot.get_channel(NARRATION_CHANNEL_ID)
    if narration_channel is None:
        print(f"⚠️  Canal de narração {NARRATION_CHANNEL_ID} não encontrado.")
        return

    key = (message.channel.id, message.author.id)
    part_info = detect_part(action)

    # ── Action sem partes ─────────────────────────────────────────────────────
    if part_info is None:
        pending = pending_actions.pop(key, None)
        if pending and pending.timer_task:
            pending.timer_task.cancel()

        await message.add_reaction("📰")
        async with message.channel.typing():
            await send_narration(message.author, message.channel, narration_channel, action)
        await bot.process_commands(message)
        return

    # ── Action em partes ──────────────────────────────────────────────────────
    part_num, total = part_info

    if key not in pending_actions:
        pending = PendingAction(total_parts=total)
        pending_actions[key] = pending
        pending.timer_task = asyncio.create_task(
            _multipart_timeout(key, message.author, message.channel, narration_channel)
        )
        await message.channel.send(
            f"📋 {message.author.mention} Ação em **{total} partes** detectada. "
            f"Você tem **{MULTIPART_TIMEOUT} segundos** para enviar todas as partes neste canal."
        )
    else:
        pending = pending_actions[key]
        pending.total_parts = total

    pending.parts[part_num] = action

    try:
        await message.add_reaction(part_emoji(part_num))
    except Exception:
        await message.add_reaction("✅")

    # Se todas as partes chegaram
    if all(i in pending.parts for i in range(1, pending.total_parts + 1)):
        if pending.timer_task:
            pending.timer_task.cancel()
        pending_actions.pop(key, None)

        combined = "\n\n".join(pending.parts[i] for i in range(1, total + 1))
        await message.channel.send(
            f"✅ {message.author.mention} Todas as **{total} partes** recebidas! Narrando..."
        )
        async with message.channel.typing():
            await send_narration(message.author, message.channel, narration_channel, combined)

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
