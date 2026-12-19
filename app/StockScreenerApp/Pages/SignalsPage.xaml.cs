using StockScreenerApp.Services;

namespace StockScreenerApp.Pages;

public partial class SignalsPage : ContentPage
{
    readonly ApiClient _api = new();
    bool _loaded;

    public SignalsPage()
    {
        InitializeComponent();
    }

    protected override async void OnAppearing()
    {
        base.OnAppearing();
        if (!_loaded) await Load();
    }

    async void OnRefreshing(object? sender, EventArgs e) => await Load();

    async void OnRunClicked(object? sender, EventArgs e)
    {
        RunButton.IsEnabled = false;
        RunButton.Text = "Analysing live prices…";
        try { await Load(run: true); }
        finally { RunButton.IsEnabled = true; RunButton.Text = "Get suggestions"; }
    }

    public async Task Load(bool run = false)
    {
        ErrorLabel.IsVisible = false;
        try
        {
            await AppSettings.EnsureDefaultsAsync();
            if (!AppSettings.IsConfigured)
            {
                DateLabel.Text = "Not connected";
                RegimeLabel.Text = "Open Settings and enter the server address and API key.";
                return;
            }
            Refresh.IsRefreshing = true;
            var day = run ? await _api.RunNow() : await _api.LatestSignals();
            DateLabel.Text = day.TradeDate is null ? "No signals yet" : $"Signals for {DateTime.Parse(day.TradeDate):ddd, dd MMM yyyy}";
            if (day.RunAt != null && DateTimeOffset.TryParse(day.RunAt, out var ra))
                DateLabel.Text += $"\nUpdated {ra.ToLocalTime():HH:mm}";
            RegimeLabel.Text = day.RegimeOk switch
            {
                true => "Market trend: OK (DSEX above its trend filter)",
                false => "Market trend: WEAK. New buys paused, only watch",
                _ => "",
            };
            RegimeLabel.TextColor = day.RegimeOk == false ? Color.FromArgb("#E65100") : Color.FromArgb("#1B8A4B");
            var order = new[] { "SELL", "BUY", "HOLD", "WATCH" };
            var titles = new Dictionary<string, string>
            {
                ["SELL"] = "Sell (your holdings)", ["BUY"] = "Buy", ["HOLD"] = "Hold (your holdings)", ["WATCH"] = "Watch (market filter off or daily buy limit)",
            };
            day.Signals.RemoveAll(s => s.IsPlaceholder);
            if (!day.Signals.Any(s => s.Action is "BUY" or "WATCH") && day.TradeDate != null)
                RegimeLabel.Text += "\nNo buy setups today.";
            List.ItemsSource = order
                .Select(a => new SignalGroup($"{titles[a]} ({day.Signals.Count(s => s.Action == a)})", day.Signals.Where(s => s.Action == a)))
                .Where(g => g.Count > 0).ToList();
            _loaded = true;
        }
        catch (Exception ex)
        {
            ErrorLabel.Text = ex.Message;
            ErrorLabel.IsVisible = true;
        }
        finally
        {
            Refresh.IsRefreshing = false;
        }
    }

    async void OnSelected(object? sender, SelectionChangedEventArgs e)
    {
        if (e.CurrentSelection.FirstOrDefault() is not Signal s || s.IsPlaceholder) return;
        List.SelectedItem = null;
        if (s.Action == "BUY")
        {
            var choice = await DisplayActionSheetAsync(s.Code, "Cancel", null, "Chart & analysis", "I bought this");
            if (choice == "I bought this") { await Navigation.PushAsync(new HoldingEditPage(null, s)); return; }
            if (choice != "Chart & analysis") return;
        }
        await Navigation.PushAsync(new StockPage(s.Code));
    }
}
