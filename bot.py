"""Discord Calorie Coach Bot met /coach, /log, /profiel en een 23:59 dagcheck."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from datetime import datetime, time, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from calculations import (
    ACTIVITY_MULTIPLIERS,
    CALORIE_MARGIN,
    GENDER_LABELS,
    GOAL_ADJUSTMENTS,
    calculate_mifflin_st_jeor,
    parse_positive_float,
    render_progress_bar,
    xp_progress_in_level,
)
from database import Database

BASE_DIR = Path(__file__).resolve().parent
PLACEHOLDER_TOKEN = "vul_hier_je_discord_bot_token_in"

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("calorie-coach-bot")


def get_timezone() -> tzinfo:
    """Leest TIMEZONE uit de omgeving met een veilige lokale fallback."""
    tz_name = os.getenv("TIMEZONE", "Europe/Brussels").strip() or "Europe/Brussels"
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        logger.warning(
            "Tijdzone '%s' niet gevonden; lokale systeemtijdzone wordt gebruikt.",
            tz_name,
        )
        return datetime.now().astimezone().tzinfo or ZoneInfo("UTC")


LOCAL_TZ = get_timezone()


class CoachDetailsModal(discord.ui.Modal, title="Jouw gegevens"):
    """Modal voor leeftijd, lengte en gewicht (binnen Discord's limiet van 5 velden)."""

    leeftijd_input: discord.ui.TextInput[CoachDetailsModal] = discord.ui.TextInput(
        label="Leeftijd (jaren)",
        placeholder="Bijv. 28",
        min_length=1,
        max_length=3,
        required=True,
    )
    lengte_input: discord.ui.TextInput[CoachDetailsModal] = discord.ui.TextInput(
        label="Lengte (cm)",
        placeholder="Bijv. 178",
        min_length=2,
        max_length=6,
        required=True,
    )
    gewicht_input: discord.ui.TextInput[CoachDetailsModal] = discord.ui.TextInput(
        label="Gewicht (kg)",
        placeholder="Bijv. 75,5",
        min_length=2,
        max_length=6,
        required=True,
    )

    def __init__(
        self,
        db: Database,
        gender: str,
        activity_level: str,
        goal: str,
    ) -> None:
        super().__init__()
        self.db = db
        self.gender = gender
        self.activity_level = activity_level
        self.goal = goal

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            age_raw = self.leeftijd_input.value.strip()
            if not age_raw.isdigit():
                raise ValueError("Leeftijd moet een geheel getal zijn (bijv. 28).")
            age = int(age_raw)
            height_cm = parse_positive_float(self.lengte_input.value)
            weight_kg = parse_positive_float(self.gewicht_input.value)

            result = calculate_mifflin_st_jeor(
                gender=self.gender,
                age=age,
                height_cm=height_cm,
                weight_kg=weight_kg,
                activity_level=self.activity_level,
                goal=self.goal,
            )
        except ValueError as exc:
            await interaction.response.send_message(
                f"Ongeldige invoer: {exc}",
                ephemeral=True,
            )
            return

        self.db.upsert_user_profile(
            user_id=interaction.user.id,
            gender=self.gender,
            age=age,
            height_cm=height_cm,
            weight_kg=weight_kg,
            activity_level=self.activity_level,
            goal=self.goal,
            calorie_goal=result["calorie_goal"],
        )

        _, activity_label = ACTIVITY_MULTIPLIERS[self.activity_level]
        _, goal_label = GOAL_ADJUSTMENTS[self.goal]

        embed = discord.Embed(
            title="Profiel opgeslagen",
            description="Je persoonlijke caloriedoel is berekend met de Mifflin-St Jeor formule.",
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Dagelijks caloriedoel",
            value=f"**{result['calorie_goal']} kcal**",
            inline=False,
        )
        embed.add_field(name="BMR (ruststofwisseling)", value=f"{result['bmr']} kcal", inline=True)
        embed.add_field(name="TDEE (verbruik)", value=f"{result['tdee']} kcal", inline=True)
        embed.add_field(name="Geslacht", value=GENDER_LABELS[self.gender], inline=True)
        embed.add_field(name="Gegevens", value=f"{age} jaar | {height_cm:g} cm | {weight_kg:g} kg", inline=True)
        embed.add_field(name="Activiteitsniveau", value=activity_label, inline=True)
        embed.add_field(name="Doel", value=goal_label, inline=True)
        embed.set_footer(text="Gebruik /log om je maaltijden bij te houden en /profiel voor je voortgang.")

        await interaction.response.send_message(embed=embed, ephemeral=True)


class CoachSetupView(discord.ui.View):
    """Interactieve keuzemenu's voor /coach gevolgd door een modal voor cijfergegevens."""

    def __init__(self, db: Database, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.db = db
        self.owner_id = owner_id
        self.gender: str | None = None
        self.activity_level: str | None = None
        self.goal: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Alleen degene die `/coach` heeft gestart kan dit formulier invullen.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.select(
        placeholder="1. Kies je geslacht",
        min_values=1,
        max_values=1,
        row=0,
        options=[
            discord.SelectOption(label="Man", value="man"),
            discord.SelectOption(label="Vrouw", value="vrouw"),
        ],
    )
    async def select_gender(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select[CoachSetupView],
    ) -> None:
        self.gender = select.values[0]
        await interaction.response.defer(ephemeral=True)

    @discord.ui.select(
        placeholder="2. Kies je activiteitsniveau",
        min_values=1,
        max_values=1,
        row=1,
        options=[
            discord.SelectOption(label=label, value=key)
            for key, (_, label) in ACTIVITY_MULTIPLIERS.items()
        ],
    )
    async def select_activity(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select[CoachSetupView],
    ) -> None:
        self.activity_level = select.values[0]
        await interaction.response.defer(ephemeral=True)

    @discord.ui.select(
        placeholder="3. Kies je doel",
        min_values=1,
        max_values=1,
        row=2,
        options=[
            discord.SelectOption(label=label, value=key)
            for key, (_, label) in GOAL_ADJUSTMENTS.items()
        ],
    )
    async def select_goal(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select[CoachSetupView],
    ) -> None:
        self.goal = select.values[0]
        await interaction.response.defer(ephemeral=True)

    @discord.ui.button(
        label="Vul leeftijd, lengte & gewicht in",
        style=discord.ButtonStyle.primary,
        row=3,
    )
    async def open_details_modal(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button[CoachSetupView],
    ) -> None:
        missing: list[str] = []
        if not self.gender:
            missing.append("geslacht")
        if not self.activity_level:
            missing.append("activiteitsniveau")
        if not self.goal:
            missing.append("doel")

        if missing:
            await interaction.response.send_message(
                f"Kies eerst nog: {', '.join(missing)}.",
                ephemeral=True,
            )
            return

        modal = CoachDetailsModal(
            db=self.db,
            gender=self.gender,
            activity_level=self.activity_level,
            goal=self.goal,
        )
        await interaction.response.send_modal(modal)


class CalorieCoachBot(commands.Bot):
    """Discord bot voor calorie-tracking, doelen en XP-streaks."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        tz: tzinfo = LOCAL_TZ,
    ) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.db = Database(db_path)
        self.tz = tz
        self._register_commands()

    def today_str(self) -> str:
        return datetime.now(self.tz).date().isoformat()

    def _register_commands(self) -> None:
        @self.tree.command(
            name="coach",
            description="Stel je profiel in en bereken je dagelijkse caloriedoel.",
        )
        async def coach_command(interaction: discord.Interaction) -> None:
            embed = discord.Embed(
                title="Calorie Coach Setup",
                description=(
                    "Selecteer hieronder eerst je **geslacht**, **activiteitsniveau** en **doel**, "
                    "en klik daarna op de knop om je leeftijd, lengte en gewicht in te vullen."
                ),
                color=discord.Color.blurple(),
            )
            view = CoachSetupView(db=self.db, owner_id=interaction.user.id)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

        @self.tree.command(
            name="log",
            description="Log calorieen voor vandaag en bekijk je voortgang.",
        )
        @app_commands.describe(
            kcal="Aantal calorieen om toe te voegen (bijv. 450)",
            omschrijving="Korte omschrijving van de maaltijd of snack",
        )
        async def log_command(
            interaction: discord.Interaction,
            kcal: app_commands.Range[int, 1, 20000],
            omschrijving: app_commands.Range[str, 1, 200],
        ) -> None:
            user = self.db.get_user(interaction.user.id)
            if user is None:
                await interaction.response.send_message(
                    "Je hebt nog geen profiel ingesteld. Gebruik eerst `/coach` om je caloriedoel te berekenen.",
                    ephemeral=True,
                )
                return

            clean_description = omschrijving.strip()
            if not clean_description:
                await interaction.response.send_message(
                    "Geef een korte omschrijving mee (bijv. `havermout met banaan`).",
                    ephemeral=True,
                )
                return

            today = self.today_str()
            daily_total = self.db.add_calorie_log(
                user_id=interaction.user.id,
                log_date=today,
                kcal=kcal,
                description=clean_description,
            )
            goal = int(user["calorie_goal"])
            progress_bar = render_progress_bar(daily_total, goal)
            diff = goal - daily_total
            if diff >= 0:
                status_text = f"Nog **{diff} kcal** over vandaag (marge: ±{CALORIE_MARGIN} kcal)."
            else:
                status_text = f"Je zit **{abs(diff)} kcal** boven je doel (marge: ±{CALORIE_MARGIN} kcal)."

            embed = discord.Embed(
                title="Maaltijd gelogd",
                description=f"**+{kcal} kcal** — {clean_description}",
                color=discord.Color.green() if abs(diff) <= CALORIE_MARGIN else discord.Color.blurple(),
            )
            embed.add_field(name="Voortgang vandaag", value=progress_bar, inline=False)
            embed.add_field(name="Status", value=status_text, inline=False)
            await interaction.response.send_message(embed=embed)

        @self.tree.command(
            name="profiel",
            description="Bekijk je caloriedoel, dagtotaal, XP, level en streak.",
        )
        async def profiel_command(interaction: discord.Interaction) -> None:
            user = self.db.get_user(interaction.user.id)
            if user is None:
                await interaction.response.send_message(
                    "Je hebt nog geen profiel ingesteld. Gebruik eerst `/coach` om te starten.",
                    ephemeral=True,
                )
                return

            today = self.today_str()
            daily_total, entry_count = self.db.get_daily_summary(interaction.user.id, today)
            recent_logs = self.db.get_recent_logs(interaction.user.id, today, limit=3)

            goal = int(user["calorie_goal"])
            xp = int(user["xp"])
            level = int(user["level"])
            streak = int(user["streak"])
            xp_in_level, xp_needed = xp_progress_in_level(xp)
            _, goal_label = GOAL_ADJUSTMENTS.get(str(user["goal"]), (0, str(user["goal"])))

            embed = discord.Embed(
                title=f"Profiel van {interaction.user.display_name}",
                description=f"Doel: **{goal_label}**",
                color=discord.Color.gold(),
            )
            embed.add_field(name="Caloriedoel", value=f"{goal} kcal / dag", inline=True)
            embed.add_field(name="Dagtotaal", value=f"{daily_total} kcal ({entry_count} logs)", inline=True)
            embed.add_field(name="Streak", value=f"{streak} dagen", inline=True)
            embed.add_field(
                name="Level & XP",
                value=f"Level **{level}** | **{xp} XP** ({xp_in_level} / {xp_needed} XP naar volgend level)",
                inline=False,
            )
            embed.add_field(
                name="Voortgang vandaag",
                value=render_progress_bar(daily_total, goal),
                inline=False,
            )
            if recent_logs:
                logs_text = "\n".join(
                    f"- {entry['kcal']} kcal: {entry['description']}" for entry in recent_logs
                )
                embed.add_field(name="Laatste logs vandaag", value=logs_text, inline=False)

            await interaction.response.send_message(embed=embed)

    async def setup_hook(self) -> None:
        self.db.init_db()
        if not self.daily_check.is_running():
            self.daily_check.start()

        guild_id_raw = os.getenv("GUILD_ID", "").strip()
        if guild_id_raw:
            try:
                guild = discord.Object(id=int(guild_id_raw))
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                logger.info(
                    "Slash commands gesynchroniseerd voor guild %s (%d commands).",
                    guild_id_raw,
                    len(synced),
                )
                return
            except ValueError:
                logger.warning("GUILD_ID '%s' is geen geldig getal; globale sync wordt gebruikt.", guild_id_raw)

        synced = await self.tree.sync()
        logger.info("Slash commands globaal gesynchroniseerd (%d commands).", len(synced))

    async def on_ready(self) -> None:
        if self.user is not None:
            logger.info("Ingelogd als %s (ID: %s)", self.user, self.user.id)

    @tasks.loop(time=time(hour=23, minute=59, tzinfo=LOCAL_TZ))
    async def daily_check(self) -> None:
        """Controleert om 23:59 wie binnen ±150 kcal van zijn doel zit."""
        target_date = self.today_str()
        results = self.db.evaluate_daily_check(target_date)
        rewarded = [r for r in results if r["status"] == "success"]
        leveled_up = [r for r in rewarded if r["leveled_up"]]

        logger.info(
            "Dagcheck %s afgerond: %d gebruikers gecontroleerd, %d beloond (+100 XP), %d level-ups.",
            target_date,
            len(results),
            len(rewarded),
            len(leveled_up),
        )

        for entry in rewarded:
            user_id = int(entry["user_id"])
            try:
                discord_user = self.get_user(user_id) or await self.fetch_user(user_id)
                lines = [
                    f"Goed gedaan op {target_date}! Je zat met **{entry['total_kcal']} / {entry['calorie_goal']} kcal** binnen je doel (±{CALORIE_MARGIN} kcal).",
                    f"Je verdient **+{entry['xp_gained']} XP** (totaal: **{entry['new_xp']} XP**) en je streak staat nu op **{entry['new_streak']} dagen**!",
                ]
                if entry["leveled_up"]:
                    lines.append(f"Level up! Je bent nu **Level {entry['new_level']}**!")
                await discord_user.send("\n".join(lines))
            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                logger.debug("Kon geen DM sturen naar gebruiker %s.", user_id)

    @daily_check.before_loop
    async def before_daily_check(self) -> None:
        await self.wait_until_ready()


def run_startup_check() -> int:
    """Controleert of de bot, commando's, database en 23:59-taak schoon laden."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        temp_db = Path(tmp_dir) / "check.db"
        bot = CalorieCoachBot(db_path=temp_db)
        bot.db.init_db()
        command_names = sorted(cmd.name for cmd in bot.tree.get_commands())
        loop_time = bot.daily_check.time
        print(
            f"Startup-check geslaagd: commands={command_names}, "
            f"daily_check_time={loop_time}, db_ok=True"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Discord Calorie Coach Bot")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Controleer imports, commando's en database zonder verbinding te maken met Discord.",
    )
    args = parser.parse_args()

    if args.check:
        return run_startup_check()

    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token or token == PLACEHOLDER_TOKEN:
        logger.error(
            "Geen geldige DISCORD_TOKEN gevonden. Kopieer .env.example naar .env en vul je Discord bot-token in."
        )
        return 1

    bot = CalorieCoachBot()
    bot.run(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
