using System.Text.Json;
using StockScreenerApp.Services;

namespace StockScreenerApp.Pages;

public class HistoryPage : ContentPage
{
    readonly ApiClient _api = new();
    readonly CollectionView _list = new() { SelectionMode = SelectionMode.Single };
    readonly RefreshView _refresh;
    readonly Label _err = new() { TextColor = Colors.Red, Padding = 16 };

    public HistoryPage()
    {
        Title = "History";
        _list.Header = new VerticalStackLayout
        {
            Children =
            {
                new Label { Text = "Past BUY signals and what happened after (stop-loss/target touched by the day's low/high).", FontSize = 12, TextColor = Colors.Gray, Padding = new Thickness(16, 10, 16, 0) },
                _err,
            },
        };
        _list.ItemTemplate = new DataTemplate(() =>
        {
            var date = new Label { FontSize = 12, TextColor = Colors.Gray, WidthRequest = 84 };
            date.SetBinding(Label.TextProperty, nameof(Signal.TradeDate));
                var code = new Label { FontSize = 15, FontAttributes = FontAttributes.Bold, WidthRequest = 110 };
            code.SetBinding(Label.TextProperty, nameof(Signal.Code));
            var price = new Label { FontSize = 14 };
            price.SetBinding(Label.TextProperty, nameof(Signal.PriceText));
            var levels = new Label { FontSize = 12, TextColor = Colors.Gray };
            levels.SetBinding(Label.TextProperty, new MultiBinding
            {
                StringFormat = "{0}   {1}",
                Bindings = { new Binding(nameof(Signal.StopText)), new Binding(nameof(Signal.TargetText)) },
            });
            var outcome = new Label { FontSize = 13, FontAttributes = FontAttributes.Bold };
            outcome.SetBinding(Label.TextProperty, nameof(Signal.OutcomeText));
            outcome.SetBinding(Label.TextColorProperty, nameof(Signal.OutcomeColor));
            return new VerticalStackLayout
            {
                Padding = new Thickness(16, 8),
                Children = { new HorizontalStackLayout { Spacing = 8, Children = { date, code, price } }, levels, outcome },
            };
        });
        _list.SelectionChanged += async (_, e) =>
        {
            if (e.CurrentSelection.FirstOrDefault() is Signal s) { _list.SelectedItem = null; await Navigation.PushAsync(new StockPage(s.Code)); }
        };
        _refresh = new RefreshView { Content = _list };
        _refresh.Refreshing += async (_, _) => await Load();
        Content = _refresh;
    }

    protected override async void OnAppearing() { base.OnAppearing(); await Load(); }

    async Task Load()
    {
        try { _err.Text = ""; _list.ItemsSource = await _api.History(90); }
        catch (Exception ex) { _err.Text = ex.Message; }
        finally { _refresh.IsRefreshing = false; }
    }
}

public class BacktestPage : ContentPage
{
    readonly ApiClient _api = new();
    readonly VerticalStackLayout _body = new() { Padding = 14, Spacing = 6 };

    public BacktestPage()
    {
        Title = "Backtest";
        Content = new ScrollView { Content = _body };
    }

    static string Pct(Dictionary<string, JsonElement> m, string k) =>
        m.TryGetValue(k, out var v) && v.ValueKind == JsonValueKind.Number ? $"{v.GetDouble() * 100:0.0}%" : "-";
    static string Num(Dictionary<string, JsonElement> m, string k, string fmt = "0.00") =>
        m.TryGetValue(k, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetDouble().ToString(fmt) : "-";

    protected override async void OnAppearing()
    {
        base.OnAppearing();
        _body.Clear();
        try
        {
            var r = await _api.Backtest();
            if (r.PerSetup.Count == 0) { _body.Add(new Label { Text = "No backtest report yet." }); return; }
            _body.Add(new Label { Text = $"Backtest of {r.Universe} A/B stocks", FontSize = 18, FontAttributes = FontAttributes.Bold });
            _body.Add(new Label { Text = $"Rules tuned on {r.TrainPeriod?[0]}…{r.TrainPeriod?[1]}, checked on unseen {r.TestPeriod?[0]}…{r.TestPeriod?[1]}. Includes 0.5% cost per trade side and T+2.", FontSize = 12, TextColor = Colors.Gray });
            var inUse = r.Chosen?.Setups ?? new List<string>();
            if (r.Chosen != null)
            {
                _body.Add(new Label { Text = $"In use: {string.Join(" + ", inUse)} (max {r.Chosen.MaxPositions} positions)", FontSize = 16, FontAttributes = FontAttributes.Bold, Margin = new Thickness(0, 12, 0, 0) });
                foreach (var (label, m) in new[] { ("Train", r.Chosen.Train), ("Test", r.Chosen.Test) })
                    _body.Add(new Label { FontSize = 13, Text = $"{label}: CAGR {Pct(m, "cagr")} vs DSEX {Pct(m, "dsex_cagr")} · Max DD {Pct(m, "max_drawdown")} · Win {Pct(m, "win_rate")} · PF {Num(m, "profit_factor")} · {Num(m, "trades", "0")} trades" });
                _body.Add(new Label { Text = "Each setup on its own:", FontSize = 13, TextColor = Colors.Gray, Margin = new Thickness(0, 12, 0, 0) });
            }
            foreach (var s in r.PerSetup)
            {
                var name = s.Params.TryGetValue("setup", out var n) ? n.GetString() : "";
                _body.Add(new Label { Text = inUse.Contains(name ?? "") ? $"{name}  ★ in use" : name, FontSize = 16, FontAttributes = FontAttributes.Bold, Margin = new Thickness(0, 12, 0, 0) });
                foreach (var (label, m) in new[] { ("Train", s.Train), ("Test", s.Test) })
                {
                    _body.Add(new Label
                    {
                        FontSize = 13,
                        Text = $"{label}: CAGR {Pct(m, "cagr")} vs DSEX {Pct(m, "dsex_cagr")} · Max DD {Pct(m, "max_drawdown")} · " +
                               $"Win {Pct(m, "win_rate")} · PF {Num(m, "profit_factor")} · {Num(m, "trades", "0")} trades",
                    });
                }
            }
            _body.Add(new Label { Text = "Past results do not guarantee future returns. Use signals as decision support.", FontSize = 12, TextColor = Colors.Gray, Margin = new Thickness(0, 16) });
        }
        catch (Exception ex) { _body.Add(new Label { Text = ex.Message, TextColor = Colors.Red }); }
    }
}

public class SettingsPage : ContentPage
{
    readonly Entry _url = new() { Placeholder = "https://your-server/…", Keyboard = Keyboard.Url };
    readonly Entry _key = new() { Placeholder = "API key", IsPassword = true };
    readonly Label _status = new() { FontSize = 13 };

    public SettingsPage()
    {
        Title = "Settings";
        var save = new Button { Text = "Save & test connection" };
        save.Clicked += async (_, _) => await SaveAndTest();
        Content = new ScrollView
        {
            Content = new VerticalStackLayout
            {
                Padding = 16, Spacing = 10,
                Children =
                {
                    new Label { Text = "Server address" }, _url, new Label { Text = "API key" }, _key, save, _status,
                    new Label { Text = "Tap 'Get suggestions' on the Signals page to analyse live prices. The server also runs it daily at 14:10 (Sun–Thu). " +
                                       "They are technical-analysis suggestions, not financial advice.", FontSize = 12, TextColor = Colors.Gray, Margin = new Thickness(0, 20, 0, 0) },
                },
            },
        };
    }

    protected override async void OnAppearing()
    {
        base.OnAppearing();
        await AppSettings.EnsureDefaultsAsync();
        _url.Text = AppSettings.BaseUrl;
        _key.Text = await AppSettings.GetApiKeyAsync();
    }

    async Task SaveAndTest()
    {
        AppSettings.BaseUrl = _url.Text ?? "";
        await AppSettings.SetApiKeyAsync(_key.Text ?? "");
        try
        {
            var s = await new ApiClient().Status();
            _status.TextColor = Color.FromArgb("#1B8A4B");
            _status.Text = $"Connected. Prices up to {s.GetProperty("last_price_date").GetString()}.";
        }
        catch (Exception ex)
        {
            _status.TextColor = Colors.Red;
            _status.Text = ex.Message;
        }
    }
}
