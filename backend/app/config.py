from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Core
    app_name: str = "Card Scout"
    database_url: str = "postgresql+asyncpg://cardscout:cardscout@db:5432/cardscout"
    data_dir: str = "/data"
    public_base_url: str = "http://192.168.1.50:8088"

    # Auth
    admin_username: str = "admin"
    admin_password: str = ""  # required; set in .env
    jwt_secret: str = ""  # required; set in .env
    session_ttl_hours: int = 24 * 7

    # Claude
    anthropic_api_key: str = ""
    claude_model: str = "claude-opus-5-5"
    claude_vision_effort: str = "medium"
    claude_agent_effort: str = "medium"
    claude_fallbacks: bool = True  # server-side refusal fallback ("default" mode)

    # Model routing: local model on the Spark first (free), Claude only when it pays off.
    # Qwen4-35B-A3B NVFP4 at high effort (A/B on 276 real photos, Dec 5: eval/CARD_AB.md). Rollback to card-vlm:
    # LOCAL_VLM_URL=http://vlm:8000/v1 LOCAL_VLM_MODEL=card-vlm LOCAL_VLM_REASONING_EFFORT= (empty)
    local_vlm_url: str = "http://vlm-qwen4:8000/v1"
    local_vlm_model: str = "card-qwen4"
    local_vlm_api_key: str = ""  # for servers that require one (e.g. TensorFold's TENSORFOLD_API_KEY)
    local_vlm_extra_body: str = ""  # JSON merged into each request, e.g. {"chat_template_kwargs":{"enable_thinking":false}}
    # Thinking models (Qwen4): off | low | high | xhigh, sent as reasoning_effort on every call; "" = don't send (card-vlm).
    # With thinking on, max_tokens and timeouts are raised to these floors so the JSON isn't cut off after the reasoning.
    local_vlm_reasoning_effort: str = "high"
    local_vlm_min_max_tokens: int = 16000
    local_vlm_min_max_tokens_tools: int = 48000
    local_vlm_reasoning_timeout: float = 300
    claude_mode: str = "cli"  # cli = Claude Code CLI on the subscription | api = ANTHROPIC_API_KEY | off
    claude_cli_token_file: str = "/run/secrets/claude_oauth_token"
    claude_cli_model: str = "sonnet"  # cheap+good for card reads; uses less of the subscription than Opus
    claude_cli_effort: str = "low"
    mcp_internal_url: str = "http://mcp:8089/mcp"
    escalate_below_id_confidence: float = 0.8  # calibrated: on the benchmark every card above 0.8 was right
    claude_review_min_usd: float = 150.0  # cards worth this much get a Claude second look (ID + condition)
    local_zoom_pass: bool = True
    gate_history_file: str = "/eval/gate_history.jsonl"  # written by scripts/regression_gate.py
    tcgcsv_enabled: bool = True  # daily TCGplayer price dump from tcgcsv.com (free); primary when TCGdex has no price
    progressive_results: bool = True  # answer as soon as ID+price+offer are ready; review/summary land a few seconds later
    embed_url: str = "http://embed:8000"  # DINOv3 image matcher; "" disables image matching

    # Telegram scan reports: every real card / deal / shelf scan's full analysis posted to a group (token in .env)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_sources: str = "glasses,phone"  # eval / e2e / simulator scans are never posted

    # Market data
    tcgdex_base: str = "https://api.tcgdex.net/v2/en"
    pokemontcg_base: str = "https://api.pokemontcg.io/v2"
    pokemontcg_api_key: str = ""  # optional, raises rate limits
    fx_base: str = "https://api.frankfurter.dev/v1"
    pricecharting_token: str = ""  # paid API token
    ebay_client_id: str = ""
    ebay_client_secret: str = ""
    ebay_marketplace_insights: bool = False  # set true only once eBay has approved the restricted scope
    ebay_marketplace: str = "EBAY_US"
    price_cache_minutes: int = 60

    # eBay seller account (your store). Secrets file is mounted read-only; see docker-compose.yml.
    ebay_secrets_file: str = "/run/secrets/ebay.json"
    ebay_writes_enabled: bool = True  # master switch; every write still needs an explicit APPROVE
    ebay_payment_policy_id: str = "247407064024"
    ebay_return_policy_id: str = "247407079024"
    ebay_shipping_free_policy_id: str = "264681428024"  # free USPS Ground Advantage
    ebay_shipping_calc_policy_id: str = "267342858024"  # buyer-paid calculated
    ebay_free_shipping_min_price: float = 20.0
    ebay_free_shipping_cost: float = 6.50
    ebay_fee_rate: float = 0.1325
    ebay_fee_tax_factor: float = 1.08
    ebay_fee_fixed: float = 0.40
    ebay_floor_ratio: float = 0.85  # Best Offer auto-decline floor as a share of list price
    ebay_promote_min_price: float = 80.0
    ebay_promote_rate: float = 5.0
    ebay_postal_code: str = ""  # optional ship-from ZIP; only needed for buyer-paid calculated shipping (not shown on listings)
    ebay_item_location: str = ""  # city, state shown on listings, e.g. "Springfield, Illinois"; never a street address
    ebay_draft_ttl_minutes: int = 15

    # Offer model defaults (assumptions, editable in the admin dashboard later)
    resale_fee_rate: float = 0.1325  # eBay trading-card final value fee, US
    resale_fixed_cost: float = 1.25  # shipping supplies + per-order fee
    target_margin: float = 0.30
    minimum_margin: float = 0.15
    opening_discount: float = 0.20  # opening offer this far below target

    # Fixtures: when true, external calls that lack credentials return clearly labeled test data
    allow_fixtures: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
