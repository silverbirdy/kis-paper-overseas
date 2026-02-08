import json
from pathlib import Path
from typing import Any


class DashboardWriter:
    def __init__(self, out_dir: str = "web", max_history: int = 400) -> None:
        self.out_dir = Path(out_dir)
        self.max_history = max_history
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.status_path = self.out_dir / "status.json"
        self.history_path = self.out_dir / "history.json"

    def write(
        self,
        symbol: str,
        targets: list[str],
        target_stats: dict[str, Any],
        exchange: str,
        broker_mode: str,
        api_status: str,
        account: dict[str, Any],
        step: int,
        row: dict[str, Any],
    ) -> None:
        payload = {
            "symbol": symbol,
            "targets": targets,
            "target_stats": target_stats,
            "exchange": exchange,
            "broker_mode": broker_mode,
            "api_status": api_status,
            "account": account,
            "step": step,
            "updated_at": row["time"],
            "data": row,
        }
        self.status_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        history = self._load_history()
        history.append(payload)
        if len(history) > self.max_history:
            history = history[-self.max_history :]
        self.history_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_history(self) -> list[dict[str, Any]]:
        if not self.history_path.exists():
            return []
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []
