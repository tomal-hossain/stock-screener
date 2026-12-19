using System.Net.Http.Json;
using System.Text.Json;

namespace StockScreenerApp.Services;

public static class AppSettings
{
    public static string BaseUrl
    {
        get => Preferences.Get("base_url", "");
        set => Preferences.Set("base_url", value.Trim().TrimEnd('/'));
    }

    public static async Task<string> GetApiKeyAsync() => await SecureStorage.GetAsync("api_key") ?? "";
    public static Task SetApiKeyAsync(string key) => SecureStorage.SetAsync("api_key", key.Trim());
    public static bool IsConfigured => !string.IsNullOrWhiteSpace(BaseUrl);

    static bool _defaultsLoaded;

    /// <summary>On first run, fill server address and key from the bundled appconfig.json (git-ignored).</summary>
    public static async Task EnsureDefaultsAsync()
    {
        if (_defaultsLoaded) return;
        _defaultsLoaded = true;
        try
        {
            if (IsConfigured && !string.IsNullOrEmpty(await GetApiKeyAsync())) return;
            using var s = await FileSystem.OpenAppPackageFileAsync("appconfig.json");
            using var doc = await JsonDocument.ParseAsync(s);
            if (!IsConfigured && doc.RootElement.TryGetProperty("base_url", out var u)) BaseUrl = u.GetString() ?? "";
            if (string.IsNullOrEmpty(await GetApiKeyAsync()) && doc.RootElement.TryGetProperty("api_key", out var k))
                await SetApiKeyAsync(k.GetString() ?? "");
        }
        catch (FileNotFoundException) { /* built without appconfig.json: enter in Settings */ }
    }
}

public class ApiClient
{
    static readonly HttpClient Http = new() { Timeout = Timeout.InfiniteTimeSpan };
    static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    async Task<HttpRequestMessage> Req(HttpMethod m, string path, object? body = null)
    {
        await AppSettings.EnsureDefaultsAsync();
        if (!AppSettings.IsConfigured)
            throw new InvalidOperationException("Set the server address in Settings first.");
        var r = new HttpRequestMessage(m, AppSettings.BaseUrl + path);
        r.Headers.Add("X-Api-Key", await AppSettings.GetApiKeyAsync());
        if (body != null) r.Content = JsonContent.Create(body, options: Json);
        return r;
    }

    async Task<T> Send<T>(HttpMethod m, string path, object? body = null, TimeSpan? timeout = null)
    {
        using var cts = new CancellationTokenSource(timeout ?? TimeSpan.FromSeconds(30));
        using var res = await Http.SendAsync(await Req(m, path, body), cts.Token);
        if (res.StatusCode == System.Net.HttpStatusCode.Unauthorized)
            throw new InvalidOperationException("API key rejected. Check Settings.");
        if (!res.IsSuccessStatusCode)
            throw new InvalidOperationException($"Server error {(int)res.StatusCode}: {await res.Content.ReadAsStringAsync()}");
        return (await res.Content.ReadFromJsonAsync<T>(Json, cts.Token))!;
    }

    public Task<SignalDay> RunNow() => Send<SignalDay>(HttpMethod.Post, "/api/signals/run", timeout: TimeSpan.FromMinutes(3));
    public Task<SignalDay> LatestSignals() => Send<SignalDay>(HttpMethod.Get, "/api/signals/latest");
    public Task<List<Signal>> History(int days = 60) => Send<List<Signal>>(HttpMethod.Get, $"/api/history?days={days}");
    public Task<List<StockInfo>> Stocks(string q = "") => Send<List<StockInfo>>(HttpMethod.Get, $"/api/stocks?q={Uri.EscapeDataString(q)}");
    public Task<StockDetail> Stock(string code) => Send<StockDetail>(HttpMethod.Get, $"/api/stocks/{Uri.EscapeDataString(code)}?days=250");
    public Task<List<Holding>> Holdings() => Send<List<Holding>>(HttpMethod.Get, "/api/holdings");
    public Task<JsonElement> AddHolding(HoldingIn h) => Send<JsonElement>(HttpMethod.Post, "/api/holdings", h);
    public Task<JsonElement> UpdateHolding(int id, HoldingIn h) => Send<JsonElement>(HttpMethod.Put, $"/api/holdings/{id}", h);
    public Task<JsonElement> CloseHolding(int id) => Send<JsonElement>(HttpMethod.Delete, $"/api/holdings/{id}");
    public Task<BacktestReport> Backtest() => Send<BacktestReport>(HttpMethod.Get, "/api/backtest");
    public Task<JsonElement> Status() => Send<JsonElement>(HttpMethod.Get, "/api/status");
}
