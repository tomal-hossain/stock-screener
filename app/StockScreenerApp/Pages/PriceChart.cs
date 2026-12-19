using StockScreenerApp.Services;

namespace StockScreenerApp.Pages;

/// <summary>Close price with EMA20/50/200 and Supertrend, RSI panel below, BUY/SELL markers.</summary>
public class PriceChart : IDrawable
{
    public List<Bar> Bars { get; set; } = new();
    public List<Signal> Signals { get; set; } = new();

    static readonly Color Price = Color.FromArgb("#263238");
    static readonly Color E20 = Color.FromArgb("#FB8C00");
    static readonly Color E50 = Color.FromArgb("#1E88E5");
    static readonly Color E200 = Color.FromArgb("#8E24AA");
    static readonly Color Up = Color.FromArgb("#1B8A4B");
    static readonly Color Down = Color.FromArgb("#C62828");

    public void Draw(ICanvas canvas, RectF r)
    {
        var bars = Bars.Where(b => b.Close is not null).ToList();
        if (bars.Count < 2) return;
        bool dark = Application.Current?.RequestedTheme == AppTheme.Dark;
        var fg = dark ? Colors.WhiteSmoke : Price;
        float left = 4, right = r.Width - 46, top = 8;
        float priceH = r.Height * 0.72f, rsiTop = priceH + 18, rsiH = r.Height - rsiTop - 6;

        var vals = bars.SelectMany(b => new[] { b.Close, b.Ema20, b.Ema50, b.Ema200 }).Where(v => v is not null).Select(v => v!.Value).ToList();
        double lo = vals.Min(), hi = vals.Max();
        double pad = (hi - lo) * 0.05 + 0.01;
        lo -= pad; hi += pad;
        float X(int i) => left + (right - left) * i / (bars.Count - 1);
        float Y(double v) => top + (float)((hi - v) / (hi - lo)) * (priceH - top);

        // grid + labels
        canvas.FontSize = 10;
        canvas.FontColor = Colors.Gray;
        canvas.StrokeColor = dark ? Color.FromArgb("#333333") : Color.FromArgb("#EEEEEE");
        canvas.StrokeSize = 1;
        for (int k = 0; k <= 4; k++)
        {
            double v = lo + (hi - lo) * k / 4;
            canvas.DrawLine(left, Y(v), right, Y(v));
            canvas.DrawString(v.ToString("0.0"), right + 4, Y(v) - 6, 42, 12, HorizontalAlignment.Left, VerticalAlignment.Center);
        }

        void Line(Func<Bar, double?> sel, Color c, float w)
        {
            canvas.StrokeColor = c;
            canvas.StrokeSize = w;
            PathF? path = null;
            for (int i = 0; i < bars.Count; i++)
            {
                var v = sel(bars[i]);
                if (v is null) { path = null; continue; }
                if (path == null) { path = new PathF(X(i), Y(v.Value)); continue; }
                path.LineTo(X(i), Y(v.Value));
                if (i == bars.Count - 1 || sel(bars[i + 1]) is null) canvas.DrawPath(path);
            }
        }

        // supertrend as dots
        for (int i = 0; i < bars.Count; i++)
        {
            var st = bars[i].StLine;
            if (st is null || st < lo || st > hi) continue;
            canvas.FillColor = bars[i].StDir > 0 ? Up.WithAlpha(0.5f) : Down.WithAlpha(0.5f);
            canvas.FillCircle(X(i), Y(st.Value), 1.4f);
        }
        Line(b => b.Ema200, E200, 1.2f);
        Line(b => b.Ema50, E50, 1.2f);
        Line(b => b.Ema20, E20, 1.2f);
        Line(b => b.Close, fg, 1.8f);

        // signal markers
        var idx = bars.Select((b, i) => (b.D[..10], i)).ToDictionary(t => t.Item1, t => t.i);
        foreach (var s in Signals)
        {
            if (s.TradeDate is null || !idx.TryGetValue(s.TradeDate[..10], out var i) || bars[i].Close is null) continue;
            bool buy = s.Action == "BUY";
            canvas.FillColor = buy ? Up : Down;
            float x = X(i), y = Y(bars[i].Close!.Value) + (buy ? 10 : -10);
            var tri = new PathF();
            if (buy) { tri.MoveTo(x, y - 6); tri.LineTo(x - 5, y + 3); tri.LineTo(x + 5, y + 3); }
            else { tri.MoveTo(x, y + 6); tri.LineTo(x - 5, y - 3); tri.LineTo(x + 5, y - 3); }
            tri.Close();
            canvas.FillPath(tri);
        }

        // legend
        float lx = left + 4;
        foreach (var (name, c) in new[] { ("Close", fg), ("EMA20", E20), ("EMA50", E50), ("EMA200", E200) })
        {
            canvas.FillColor = c;
            canvas.FillRectangle(lx, top + 2, 10, 3);
            canvas.FontColor = Colors.Gray;
            canvas.DrawString(name, lx + 13, top - 3, 50, 12, HorizontalAlignment.Left, VerticalAlignment.Center);
            lx += 58;
        }

        // RSI panel
        float RY(double v) => rsiTop + (float)((100 - v) / 100) * rsiH;
        canvas.StrokeColor = dark ? Color.FromArgb("#333333") : Color.FromArgb("#E0E0E0");
        canvas.StrokeSize = 1;
        canvas.DrawRectangle(left, rsiTop, right - left, rsiH);
        canvas.StrokeDashPattern = new float[] { 3, 3 };
        canvas.DrawLine(left, RY(70), right, RY(70));
        canvas.DrawLine(left, RY(30), right, RY(30));
        canvas.StrokeDashPattern = null;
        canvas.FontColor = Colors.Gray;
        canvas.DrawString("RSI 14", right + 4, rsiTop, 42, 12, HorizontalAlignment.Left, VerticalAlignment.Top);
        canvas.StrokeColor = Color.FromArgb("#7E57C2");
        canvas.StrokeSize = 1.3f;
        PathF? rp = null;
        for (int i = 0; i < bars.Count; i++)
        {
            if (bars[i].Rsi is not { } v) continue;
            if (rp == null) rp = new PathF(X(i), RY(v)); else rp.LineTo(X(i), RY(v));
        }
        if (rp != null) canvas.DrawPath(rp);
    }
}
