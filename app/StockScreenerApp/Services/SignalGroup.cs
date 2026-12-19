namespace StockScreenerApp.Services;

public class SignalGroup : List<Signal>
{
    public string Title { get; }

    public SignalGroup(string title, IEnumerable<Signal> items) : base(items)
    {
        Title = title;
    }
}
