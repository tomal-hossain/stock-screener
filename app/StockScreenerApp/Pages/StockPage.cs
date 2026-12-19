using System.Text.Json;
using StockScreenerApp.Services;

namespace StockScreenerApp.Pages;

public class StockPage : ContentPage
{
    readonly string _code;
    readonly ApiClient _api = new();
    readonly PriceChart _chart = new();
    readonly GraphicsView _chartView;
    readonly VerticalStackLayout _body = new() { Padding = 14, Spacing = 8 };
    readonly ActivityIndicator _busy = new() { IsRunning = true };
    int _range = 120;
    List<Bar> _allBars = new();

    public StockPage(string code)
    {
        _code = code;
        Title = code;
        _chartView = new GraphicsView { Drawable = _chart, HeightRequest = 330 };
        Content = new ScrollView { Content = _body };
        _body.Add(_busy);
    }

    protected override async void OnAppearing()
    {
        base.OnAppearing();
        if (_allBars.Count > 0) return;
        try
        {
            var d = await _api.Stock(_code);
            _allBars = d.Bars;
            Render(d);
        }
        catch (Exception ex)
        {
            _body.Clear();
            _body.Add(new Label { Text = ex.Message, TextColor = Colors.Red });
        }
    }

    static Label L(string text, double size = 14, bool bold = false, Color? color = null) =>
        new() { Text = text, FontSize = size, FontAttributes = bold ? FontAttributes.Bold : FontAttributes.None, TextColor = color ?? Colors.Gray };

    string Inst(JsonElement e, string k) => e.TryGetProperty(k, out var v) && v.ValueKind != JsonValueKind.Null ? v.ToString() : "";

    void Render(StockDetail d)
    {
        _body.Clear();
        var name = Inst(d.Instrument, "name");
        double? Lt(string k) => d.Latest.TryGetValue(k, out var v) ? v : null;
        _body.Add(new Label { Text = name, FontSize = 18, FontAttributes = FontAttributes.Bold });
        _body.Add(L($"{Inst(d.Instrument, "sector")} · Category {Inst(d.Instrument, "category")} · NAV {Inst(d.Instrument, "nav")} · EPS {Inst(d.Instrument, "eps")}", 12));
        _body.Add(new Label { Text = $"৳{Lt("close"):0.0}    Score {Lt("score"):0}/100", FontSize = 22, FontAttributes = FontAttributes.Bold });

        var ranges = new HorizontalStackLayout { Spacing = 6 };
        foreach (var n in new[] { 60, 120, 250 })
        {
            var b = new Button { Text = n == 250 ? "1Y" : $"{n / 20}M", Padding = new Thickness(12, 2), HeightRequest = 34, FontSize = 12 };
            b.Clicked += (_, _) => { _range = n; ApplyRange(d); };
            ranges.Add(b);
        }
        _body.Add(ranges);
        _body.Add(_chartView);
        ApplyRange(d);

        var grid = new Grid { ColumnDefinitions = new ColumnDefinitionCollection(new ColumnDefinition(GridLength.Star), new ColumnDefinition(GridLength.Star), new ColumnDefinition(GridLength.Star)), RowSpacing = 4 };
        var stats = new (string, string)[]
        {
            ("RSI", $"{Lt("rsi"):0.0}"), ("ADX", $"{Lt("adx"):0.0}"), ("ATR", $"{Lt("atr"):0.00}"),
            ("Vol × avg", $"{Lt("vol_ratio"):0.00}"), ("MACD hist", $"{Lt("macd_hist"):0.000}"),
            ("Supertrend", Lt("st_dir") > 0 ? $"Up ({Lt("st_line"):0.0})" : $"Down ({Lt("st_line"):0.0})"),
            ("EMA20", $"{Lt("ema20"):0.0}"), ("EMA50", $"{Lt("ema50"):0.0}"), ("EMA200", $"{Lt("ema200"):0.0}"),
        };
        for (int i = 0; i < stats.Length; i++)
        {
            if (i % 3 == 0) grid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
            var cell = new VerticalStackLayout { Children = { L(stats[i].Item1, 11), new Label { Text = stats[i].Item2, FontSize = 15, FontAttributes = FontAttributes.Bold } } };
            grid.Add(cell, i % 3, i / 3);
        }
        _body.Add(grid);

        _body.Add(new Label { Text = "Score factors", FontSize = 16, FontAttributes = FontAttributes.Bold, Margin = new Thickness(0, 10, 0, 0) });
        foreach (var f in d.Factors)
        {
            _body.Add(new HorizontalStackLayout
            {
                Spacing = 8,
                Children = { new Label { Text = f.Mark, TextColor = f.MarkColor, FontSize = 15 }, new Label { Text = $"{f.Name}  (+{f.Weight:0})", FontSize = 13 } },
            });
        }

        if (d.Signals.Count > 0)
        {
            _body.Add(new Label { Text = "Past signals", FontSize = 16, FontAttributes = FontAttributes.Bold, Margin = new Thickness(0, 10, 0, 0) });
            foreach (var s in d.Signals)
                _body.Add(new Label { Text = $"{s.TradeDate}   {s.Action}   ৳{s.Price:0.0}", TextColor = s.ActionColor, FontSize = 13 });
        }
    }

    void ApplyRange(StockDetail d)
    {
        _chart.Bars = _allBars.TakeLast(_range).ToList();
        _chart.Signals = d.Signals;
        _chartView.Invalidate();
    }
}
