"""Central configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Mumbai": (19.0590, 72.8782),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Chennai": (13.0689, 80.2747),
    "Pune": (18.5116, 73.8745),
}

# Case-insensitive lookup helper so user inputs like "bengaluru" still resolve cleanly.
CITY_CANONICAL: dict[str, str] = {c.lower(): c for c in CITY_CENTERS}

VALID_DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    database_url: str = "sqlite:///./twiggy.db"
    seed_on_startup: bool = True

    # OpenAI-compatible LLM settings
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_input_cost_per_m: float = 0.15
    llm_output_cost_per_m: float = 0.60

    # MCP TransportSecuritySettings (comma-separated lists)
    allowed_hosts: str = "localhost,localhost:*,127.0.0.1,127.0.0.1:*"
    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"

    # Auth & business rules
    token_ttl_days: int = 30
    travel_speed_kmph: float = 25.0
    enforce_open_hours: bool = False
    high_value_threshold: int = 2000
    max_item_qty: int = 50
    confirmation_ttl_seconds: int = 300
    order_status_step_seconds: int = 15

    # Internal loopback URL for Genie's MCP client
    internal_mcp_url: str = ""
    # Automatically provided by Render in production
    render_external_hostname: str = ""

    def normalized_database_url(self) -> str:
        # Render / Neon sometimes provide postgres:// or postgresql://; SQLAlchemy + psycopg3 expects postgresql+psycopg://
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://"):]
        return url

    def allowed_hosts_list(self) -> list[str]:
        hosts = [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]
        if self.render_external_hostname:
            rh = self.render_external_hostname.strip()
            if rh not in hosts:
                hosts.append(rh)
            if f"{rh}:*" not in hosts:
                hosts.append(f"{rh}:*")
        # Allow internal testclient host during automated tests
        if "testserver" not in hosts:
            hosts.append("testserver")
        return hosts

    def allowed_origins_list(self) -> list[str]:
        origins = [o.strip() for o in self.allowed_origins.split(",") if o.strip()]
        if self.render_external_hostname:
            ro = f"https://{self.render_external_hostname.strip()}"
            if ro not in origins:
                origins.append(ro)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
