using StockScreenerApp.Services;

namespace StockScreenerApp.Pages;

/// <summary>Your open positions. The analysis checks exit rules on these and shows SELL / HOLD.</summary>
public class HoldingsPage : ContentPage
{
    readonly ApiClient _api = new();
    readonly CollectionView _list;
    readonly RefreshView _refresh;
    readonly Label _summary = new() { Padding = new Thickness(16, 10), FontSize = 13, TextColor = Colors.Gray };

    public HoldingsPage()
    {
        Title = "Holdings";
        ToolbarItems.Add(new ToolbarItem("Add", null, async () => await Navigation.PushAsync(new HoldingEditPage(null))));
        _list = new CollectionView
        {
            SelectionMode = SelectionMode.Single,
            Header = _summary,
            EmptyView = new Label
            {
                Text = "No holdings. When you buy a suggested stock, tap it on the Signals page and choose 'I bought this', or tap Add. The app then tells you when to sell.",
                Margin = 30, HorizontalTextAlignment = TextAlignment.Center, TextColor = Colors.Gray,
            },
            ItemTemplate = new DataTemplate(() =>
            {
                var code = new Label { FontSize = 17, FontAttributes = FontAttributes.Bold };
                code.SetBinding(Label.TextProperty, nameof(Holding.Code));
                var name = new Label { FontSize = 12, TextColor = Colors.Gray, LineBreakMode = LineBreakMode.TailTruncation };
                name.SetBinding(Label.TextProperty, nameof(Holding.Name));
                var sum = new Label { FontSize = 12 };
                sum.SetBinding(Label.TextProperty, nameof(Holding.Summary));
                var last = new Label { FontSize = 16, FontAttributes = FontAttributes.Bold, HorizontalTextAlignment = TextAlignment.End };
                last.SetBinding(Label.TextProperty, nameof(Holding.LastText));
                var pnl = new Label { FontSize = 14, HorizontalTextAlignment = TextAlignment.End };
                pnl.SetBinding(Label.TextProperty, nameof(Holding.PnlText));
                pnl.SetBinding(Label.TextColorProperty, nameof(Holding.PnlColor));
                var g = new Grid
                {
                    ColumnDefinitions = new ColumnDefinitionCollection(new ColumnDefinition(GridLength.Star), new ColumnDefinition(GridLength.Auto)),
                    RowDefinitions = new RowDefinitionCollection(new RowDefinition(GridLength.Auto), new RowDefinition(GridLength.Auto), new RowDefinition(GridLength.Auto)),
                    RowSpacing = 2,
                };
                g.Add(code, 0, 0); g.Add(last, 1, 0); g.Add(name, 0, 1); g.Add(pnl, 1, 1); g.Add(sum, 0, 2);
                return new Border { Content = g, Margin = new Thickness(12, 4), Padding = 12, StrokeShape = new Microsoft.Maui.Controls.Shapes.RoundRectangle { CornerRadius = 10 } };
            }),
        };
        _list.SelectionChanged += async (_, e) =>
        {
            if (e.CurrentSelection.FirstOrDefault() is not Holding h) return;
            _list.SelectedItem = null;
            var choice = await DisplayActionSheetAsync(h.Code, "Cancel", null, "Chart & analysis", "Edit", "I sold it");
            if (choice == "Chart & analysis") await Navigation.PushAsync(new StockPage(h.Code));
            else if (choice == "Edit") await Navigation.PushAsync(new HoldingEditPage(h));
            else if (choice == "I sold it" && await DisplayAlertAsync("Sold?", $"Remove {h.Code} from holdings?", "Yes", "No"))
            {
                await _api.CloseHolding(h.Id);
                await Load();
            }
        };
        _refresh = new RefreshView { Content = _list };
        _refresh.Refreshing += async (_, _) => await Load();
        Content = _refresh;
    }

    protected override async void OnAppearing()
    {
        base.OnAppearing();
        await Load();
    }

    async Task Load()
    {
        try
        {
            await AppSettings.EnsureDefaultsAsync();
            if (!AppSettings.IsConfigured) { _summary.Text = "Set up the server in Settings."; return; }
            var items = await _api.Holdings();
            _list.ItemsSource = items;
            double cost = items.Sum(h => h.Qty * h.AvgPrice);
            double value = items.Sum(h => h.Qty * (h.LastClose ?? h.AvgPrice));
            _summary.Text = items.Count == 0 ? "" : $"Invested ৳{cost:N0}  ·  Value ৳{value:N0}  ·  P/L {(value / cost - 1) * 100:+0.0;-0.0}%";
        }
        catch (Exception ex) { _summary.Text = ex.Message; }
        finally { _refresh.IsRefreshing = false; }
    }
}

public class HoldingEditPage : ContentPage
{
    readonly ApiClient _api = new();
    readonly Holding? _h;
    readonly string? _setup;
    readonly Entry _code = new() { Placeholder = "Ticker, e.g. GP", Keyboard = Keyboard.Text };
    readonly Entry _qty = new() { Placeholder = "Quantity", Keyboard = Keyboard.Numeric };
    readonly Entry _price = new() { Placeholder = "Average buy price", Keyboard = Keyboard.Numeric };
    readonly DatePicker _date = new() { Format = "dd MMM yyyy" };
    readonly Entry _notes = new() { Placeholder = "Notes (optional)" };
    readonly Label _err = new() { TextColor = Colors.Red };

    public HoldingEditPage(Holding? h, Signal? fromSignal = null)
    {
        _h = h;
        Title = h == null ? "Add holding" : $"Edit {h.Code}";
        if (h != null)
        {
            _code.Text = h.Code; _qty.Text = h.Qty.ToString(); _price.Text = h.AvgPrice.ToString("0.##");
            _date.Date = DateTime.Parse(h.BuyDate); _notes.Text = h.Notes; _setup = h.Setup;
        }
        else
        {
            _date.Date = DateTime.Today;
            if (fromSignal != null)
            {
                _code.Text = fromSignal.Code;
                _price.Text = fromSignal.Price?.ToString("0.##");
                _setup = fromSignal.SetupKey;
            }
        }
        var save = new Button { Text = "Save" };
        save.Clicked += async (_, _) => await Save();
        Content = new ScrollView
        {
            Content = new VerticalStackLayout
            {
                Padding = 16, Spacing = 10,
                Children =
                {
                    new Label { Text = "Ticker" }, _code, new Label { Text = "Quantity" }, _qty,
                    new Label { Text = "Average buy price (৳)" }, _price, new Label { Text = "Buy date" }, _date,
                    _notes, save, _err,
                    new Label { Text = "The buy date matters: sell rules use the highest close since that day and respect T+2 settlement.", FontSize = 12, TextColor = Colors.Gray },
                },
            },
        };
    }

    async Task Save()
    {
        _err.Text = "";
        if (string.IsNullOrWhiteSpace(_code.Text) || !int.TryParse(_qty.Text, out var q) || q <= 0 ||
            !double.TryParse(_price.Text, out var p) || p <= 0)
        {
            _err.Text = "Enter ticker, a whole-number quantity and a price.";
            return;
        }
        var body = new HoldingIn
        {
            Code = _code.Text.Trim().ToUpperInvariant(), Qty = q, AvgPrice = p,
            BuyDate = (_date.Date ?? DateTime.Today).ToString("yyyy-MM-dd"), Notes = _notes.Text, Setup = _setup,
        };
        try
        {
            if (_h == null) await _api.AddHolding(body); else await _api.UpdateHolding(_h.Id, body);
            await Navigation.PopAsync();
        }
        catch (Exception ex) { _err.Text = ex.Message; }
    }
}
