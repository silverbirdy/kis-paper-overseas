from dataclasses import dataclass
from datetime import datetime


@dataclass
class Tick:
    symbol: str
    price: float
    timestamp: datetime


@dataclass
class Position:
    symbol: str
    quantity: int = 0
    avg_price: float = 0.0
