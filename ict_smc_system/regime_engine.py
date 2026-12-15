"""Data-Driven Trade Probability Scorer (Pure NumPy Logistic Regression).

Learns setup weights directly from historical trade outcomes (e.g.
xauusd_6m_simulation_trades.csv) instead of using hardcoded manual weights.
"""
import json
import math
import os
from typing import Any, Dict, List, Optional
import numpy as np
import pandas as pd


class DataDrivenTradeScorer:
    """Fits a regularized logistic regression model on historical trade logs."""

    def __init__(self, lr: float = 0.1, epochs: int = 800, l2: float = 0.01):
        self.lr = lr
        self.epochs = epochs
        self.l2 = l2
        self.weights: Optional[np.ndarray] = None
        self.bias: float = 0.0
        self.mean: Optional[np.ndarray] = None
        self.std: Optional[np.ndarray] = None
        self.is_fitted: bool = False
        self.train_accuracy: float = 0.0
        self.sample_count: int = 0

    @staticmethod
    def _extract_features(
        planned_rr: float,
        entry_price: float,
        stop_loss: float,
        direction: str,
        hour_utc: int,
    ) -> List[float]:
        risk_pct = abs(entry_price - stop_loss) / entry_price if entry_price > 0 else 0.0
        is_long = 1.0 if str(direction).upper() in ("BUY", "LONG", "BULLISH") else 0.0
        angle = 2.0 * math.pi * (hour_utc % 24) / 24.0
        return [
            float(planned_rr),
            float(risk_pct * 100.0),
            is_long,
            math.sin(angle),
            math.cos(angle),
        ]

    @staticmethod
    def _sigmoid(z: np.ndarray) -> np.ndarray:
        z = np.clip(z, -30.0, 30.0)
        return 1.0 / (1.0 + np.exp(-z))

    def fit_from_csv(self, csv_path: str, journal_path: Optional[str] = None) -> Dict[str, Any]:
        """Train model weights from historical trade CSV plus closed live paper trades."""
        X_rows: List[List[float]] = []
        y_rows: List[float] = []

        if os.path.exists(csv_path):
            df = pd.read_csv(csv_path)
            if not df.empty and "r_multiple" in df.columns:
                df = df[df["is_closed"] == True].copy()
                for _, row in df.iterrows():
                    sl = float(row.get("initial_sl") or row.get("stop_loss") or 0.0)
                    entry = float(row.get("entry_price") or 0.0)
                    rr = float(row.get("planned_rr") or 2.0)
                    if entry <= 0 or sl <= 0:
                        continue
                    ts = pd.to_datetime(row["entry_time"], utc=True, errors="coerce")
                    hour = int(ts.hour) if pd.notna(ts) else 12
                    X_rows.append(
                        self._extract_features(rr, entry, sl, str(row.get("signal_type", "BUY")), hour)
                    )
                    y_rows.append(1.0 if float(row["r_multiple"]) > 0 else 0.0)

        if journal_path and os.path.exists(journal_path):
            try:
                with open(journal_path, "r", encoding="utf-8") as f:
                    journal = json.load(f)
                if isinstance(journal, list):
                    for tr in journal:
                        if tr.get("status") not in ("TP_HIT", "SL_HIT", "PARTIAL_TP1_BE"):
                            continue
                        entry = float(tr.get("entryPrice") or 0.0)
                        sl = float(tr.get("initialStopLoss") or tr.get("stopLoss") or 0.0)
                        rr = float(tr.get("riskReward") or 2.0)
                        if entry <= 0 or sl <= 0:
                            continue
                        ts = pd.to_datetime(tr.get("openedAtIso"), utc=True, errors="coerce")
                        hour = int(ts.hour) if pd.notna(ts) else 12
                        pnl_r = float(tr.get("grossPnlR", tr.get("pnlR", 0.0)))
                        X_rows.append(
                            self._extract_features(rr, entry, sl, str(tr.get("direction", "LONG")), hour)
                        )
                        y_rows.append(1.0 if pnl_r > 0 else 0.0)
            except Exception:
                pass

        if len(X_rows) < 10:
            return {"fitted": False, "reason": "insufficient_samples"}

        X = np.asarray(X_rows, dtype=float)
        y = np.asarray(y_rows, dtype=float)
        self.sample_count = len(y)

        self.mean = X.mean(axis=0)
        self.std = np.where(X.std(axis=0) > 1e-8, X.std(axis=0), 1.0)
        Xn = (X - self.mean) / self.std

        w = np.zeros(Xn.shape[1], dtype=float)
        b = 0.0
        n = float(len(y))

        for _ in range(self.epochs):
            preds = self._sigmoid(Xn @ w + b)
            err = preds - y
            dw = (Xn.T @ err) / n + self.l2 * w
            db = float(np.mean(err))
            w -= self.lr * dw
            b -= self.lr * db

        self.weights = w
        self.bias = b
        self.is_fitted = True

        final_preds = (self._sigmoid(Xn @ w + b) >= 0.5).astype(float)
        self.train_accuracy = round(float(np.mean(final_preds == y)) * 100.0, 2)
        return {
            "fitted": True,
            "samples": self.sample_count,
            "trainAccuracyPct": self.train_accuracy,
            "weights": [round(float(x), 4) for x in w],
        }

    def predict_win_probability(
        self,
        planned_rr: float,
        entry_price: float,
        stop_loss: float,
        direction: str,
        hour_utc: int,
    ) -> float:
        """Return learned probability (0.0 - 1.0) that the setup finishes profitable."""
        if not self.is_fitted or self.weights is None or self.mean is None or self.std is None:
            return 0.5
        x = np.asarray(
            self._extract_features(planned_rr, entry_price, stop_loss, direction, hour_utc),
            dtype=float,
        )
        xn = (x - self.mean) / self.std
        return round(float(self._sigmoid(xn @ self.weights + self.bias)), 4)

