using System.Text.Json;
using System.Text.Json.Serialization;

namespace StockScreenerApp.Services;

public class SignalDay
{
    [JsonPropertyName("trade_date")] public string? TradeDate { get; set; }
    [JsonPropertyName("run_at")] public string? RunAt { get; set; }
    [JsonPropertyName("regime_ok")] public bool? RegimeOk { get; set; }
    [JsonPropertyName("signals")] public List<Signal> Signals { get; set; } = new();
}

public class Signal
{
    [JsonPropertyName("trade_date")] public string? TradeDate { get; set; }
    [JsonPropertyName("code")] public string Code { get; set; } = "";
    [JsonPropertyName("action")] public string Action { get; set; } = "";
    [JsonPropertyName("score")] public double? Score { get; set; }
    [JsonPropertyName("price")] public double? Price { get; set; }
    [JsonPropertyName("stop_loss")] public double? StopLoss { get; set; }
    [JsonPropertyName("target")] public double? Target { get; set; }
    [JsonPropertyName("reasons")] public JsonElement Reasons { get; set; }
    [JsonPropertyName("status")] public string? Status { get; set; }
    [JsonPropertyName("exit_date")] public string? ExitDate { get; set; }
    [JsonPropertyName("result_pct")] public double? ResultPct { get; set; }

    public bool IsPlaceholder => Code == "-";
    public string OutcomeText => Status is null ? "" : $"{Status} {ResultPct:+0.0;-0.0}%" + (ExitDate is null ? "" : $" on {ExitDate}");
    public Color OutcomeColor => Status switch
    {
        "Target hit" => Color.FromArgb("#1B8A4B"),
        "Stop hit" => Color.FromArgb("#C62828"),
        _ => (ResultPct ?? 0) >= 0 ? Color.FromArgb("#2E7D32") : Color.FromArgb("#E65100"),
    };

    string? R(string key) => Reasons.ValueKind == JsonValueKind.Object && Reasons.TryGetProperty(key, out var v)
        ? (v.ValueKind == JsonValueKind.String ? v.GetString() : v.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined ? null : v.ToString())
        : null;

    public string Name => R("name") ?? "";
    public string? SetupKey => R("setup_key");
    public string ExitPlan => R("exit_plan") ?? "";
    public string Seasonal => R("seasonal") ?? "";
    public bool HasSeasonal => Seasonal.Length > 0;
    public bool HasExitPlan => Action == "BUY" && ExitPlan.Length > 0;
    public string Setup => R("setup") ?? R("exit") ?? "";
    public string Note => R("note") ?? "";
    public bool HasNote => !string.IsNullOrEmpty(Note);
    public string Factors
    {
        get
        {
            if (Reasons.ValueKind != JsonValueKind.Object) return "";
            var items = new List<string?>();
            // filters the setup passed come first, then the score factors
            foreach (var key in new[] { "filters", "factors" })
                if (Reasons.TryGetProperty(key, out var f) && f.ValueKind == JsonValueKind.Array)
                    items.AddRange(f.EnumerateArray().Select(x => x.GetString()));
            return string.Join(" • ", items.Where(x => !string.IsNullOrEmpty(x)));
        }
    }
    public bool HasFactors => Factors.Length > 0;

    public string PriceText => Price is null ? "" : $"৳{Price:0.0}";
    public string ScoreText => Score is null ? "" : $"Score {Score:0}";
    public string StopText => StopLoss is null ? "" : $"Stop ৳{StopLoss:0.0}";
    public string TargetText => Target is null ? "" : $"Target ৳{Target:0.0}";
    public string Detail
    {
        get
        {
            var parts = new List<string>();
            if (Action is "SELL" or "HOLD")
            {
                if (R("pnl_pct") is { } pl) parts.Add($"P/L {pl}%");
                if (R("days_held") is { } dh) parts.Add($"{dh} days held");
                return string.Join("  ·  ", parts);
            }
            if (R("risk_pct") is { } rk && R("reward_pct") is { } rw)
                parts.Add($"Risk -{rk}% / Reward +{rw}%" + (R("reward_risk") is { } rr ? $" (1:{rr})" : ""));
            else if (R("risk_pct") is { } rk2) parts.Add($"Risk -{rk2}%");
            if (R("max_hold") is { } mh) parts.Add($"Review after {mh} trading days");
            if (R("rsi") is { } r) parts.Add($"RSI {r}");
            if (R("vol_ratio") is { } v) parts.Add($"Vol {v}×");
            return string.Join("  ·  ", parts);
        }
    }
    public Color ActionColor => Action switch
    {
        "BUY" => Color.FromArgb("#1B8A4B"),
        "SELL" => Color.FromArgb("#C62828"),
        "HOLD" => Color.FromArgb("#1565C0"),
        _ => Color.FromArgb("#757575"),
    };
}

public class Holding
{
    [JsonPropertyName("id")] public int Id { get; set; }
    [JsonPropertyName("code")] public string Code { get; set; } = "";
    [JsonPropertyName("name")] public string? Name { get; set; }
    [JsonPropertyName("qty")] public int Qty { get; set; }
    [JsonPropertyName("avg_price")] public double AvgPrice { get; set; }
    [JsonPropertyName("buy_date")] public string BuyDate { get; set; } = "";
    [JsonPropertyName("notes")] public string? Notes { get; set; }
    [JsonPropertyName("setup")] public string? Setup { get; set; }
    [JsonPropertyName("last_close")] public double? LastClose { get; set; }

    public double? PnlPct => LastClose is null ? null : (LastClose / AvgPrice - 1) * 100;
    public string PnlText => PnlPct is null ? "" : $"{PnlPct:+0.0;-0.0}%";
    public Color PnlColor => (PnlPct ?? 0) >= 0 ? Color.FromArgb("#1B8A4B") : Color.FromArgb("#C62828");
    public string Summary => $"{Qty} @ ৳{AvgPrice:0.00}  ·  since {BuyDate}";
    public string LastText => LastClose is null ? "" : $"৳{LastClose:0.0}";
}

public class HoldingIn
{
    [JsonPropertyName("code")] public string Code { get; set; } = "";
    [JsonPropertyName("qty")] public int Qty { get; set; }
    [JsonPropertyName("avg_price")] public double AvgPrice { get; set; }
    [JsonPropertyName("buy_date")] public string BuyDate { get; set; } = "";
    [JsonPropertyName("notes")] public string? Notes { get; set; }
    [JsonPropertyName("setup")] public string? Setup { get; set; }
}

public class StockInfo
{
    [JsonPropertyName("code")] public string Code { get; set; } = "";
    [JsonPropertyName("name")] public string? Name { get; set; }
    [JsonPropertyName("sector")] public string? Sector { get; set; }
    [JsonPropertyName("category")] public string? Category { get; set; }
    [JsonPropertyName("close")] public double? Close { get; set; }
    public string Line => $"{Code}  ·  {Category}  ·  {Sector}";
    public string CloseText => Close is null ? "" : $"৳{Close:0.0}";
}

public class StockDetail
{
    [JsonPropertyName("instrument")] public JsonElement Instrument { get; set; }
    [JsonPropertyName("latest")] public Dictionary<string, double?> Latest { get; set; } = new();
    [JsonPropertyName("factors")] public List<Factor> Factors { get; set; } = new();
    [JsonPropertyName("bars")] public List<Bar> Bars { get; set; } = new();
    [JsonPropertyName("signals")] public List<Signal> Signals { get; set; } = new();
}

public class Factor
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("weight")] public double Weight { get; set; }
    [JsonPropertyName("value")] public double Value { get; set; }
    public string Mark => Value >= 1 ? "✔" : Value > 0 ? "◐" : "✘";
    public Color MarkColor => Value >= 1 ? Color.FromArgb("#1B8A4B") : Value > 0 ? Color.FromArgb("#F9A825") : Color.FromArgb("#9E9E9E");
}

public class Bar
{
    [JsonPropertyName("d")] public string D { get; set; } = "";
    [JsonPropertyName("open")] public double? Open { get; set; }
    [JsonPropertyName("high")] public double? High { get; set; }
    [JsonPropertyName("low")] public double? Low { get; set; }
    [JsonPropertyName("close")] public double? Close { get; set; }
    [JsonPropertyName("volume")] public double? Volume { get; set; }
    [JsonPropertyName("ema20")] public double? Ema20 { get; set; }
    [JsonPropertyName("ema50")] public double? Ema50 { get; set; }
    [JsonPropertyName("ema200")] public double? Ema200 { get; set; }
    [JsonPropertyName("rsi")] public double? Rsi { get; set; }
    [JsonPropertyName("st_line")] public double? StLine { get; set; }
    [JsonPropertyName("st_dir")] public double? StDir { get; set; }
}

public class BacktestReport
{
    [JsonPropertyName("created")] public string? Created { get; set; }
    [JsonPropertyName("train_period")] public List<string>? TrainPeriod { get; set; }
    [JsonPropertyName("test_period")] public List<string>? TestPeriod { get; set; }
    [JsonPropertyName("universe")] public int Universe { get; set; }
    [JsonPropertyName("winner")] public Dictionary<string, JsonElement>? Winner { get; set; }
    [JsonPropertyName("per_setup")] public List<SetupResult> PerSetup { get; set; } = new();
    [JsonPropertyName("chosen")] public ChosenResult? Chosen { get; set; }
}

public class ChosenResult
{
    [JsonPropertyName("setups")] public List<string> Setups { get; set; } = new();
    [JsonPropertyName("max_positions")] public int MaxPositions { get; set; }
    [JsonPropertyName("train")] public Dictionary<string, JsonElement> Train { get; set; } = new();
    [JsonPropertyName("test")] public Dictionary<string, JsonElement> Test { get; set; } = new();
}

public class SetupResult
{
    [JsonPropertyName("params")] public Dictionary<string, JsonElement> Params { get; set; } = new();
    [JsonPropertyName("train")] public Dictionary<string, JsonElement> Train { get; set; } = new();
    [JsonPropertyName("test")] public Dictionary<string, JsonElement> Test { get; set; } = new();
}
