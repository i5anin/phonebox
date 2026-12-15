$ErrorActionPreference = 'Stop'
$local = 'http://127.0.0.1:8765/api'

try {
    $settings = Invoke-RestMethod "$local/settings" -TimeoutSec 4 -MaximumRedirection 0
    if ('gitea-history' -notin $settings.pages.widgets.id) { return }
    $config = Get-Content "$env:APPDATA/PhoneBox/config.json" -Raw | ConvertFrom-Json
    if (!$config.gitea.enabled -or !$config.gitea.token) { return }
    $server = ([uri]$config.gitea.host).AbsoluteUri.TrimEnd('/')
    if ($server -notmatch '^https://') { return }
    $headers = @{ Authorization = "token $($config.gitea.token)" }
    function Get-PullRows([string]$query) {
        $url = "$server/api/v1/repos/issues/search?type=pulls&limit=50&$query"
        $rows = Invoke-RestMethod $url -Headers $headers -MaximumRedirection 0 -TimeoutSec 12
        foreach ($row in $rows) {
            if (!$row.pull_request) { continue }
            $status = if ($row.pull_request.merged) { 'Влит' } elseif ($row.state -eq 'open') { 'Открыт' } else { 'Закрыт' }
            [ordered]@{
                repo = $row.repository.name
                number = $row.number
                title = $row.title
                status = $status
                date = ([datetimeoffset]$row.updated_at).ToLocalTime().ToString('dd.MM')
            }
        }
    }
    $open = @(Get-PullRows 'created=true&state=open&sort=updated')
    $closed = @(Get-PullRows 'created=true&state=closed&sort=updated')
    $review = @(Get-PullRows 'review_requested=true&state=open&sort=updated')
    $data = @{
        mine = @(($open + $closed) | Select-Object -First 12)
        open = $open.Count
        review = @($review | Select-Object -First 8)
    }
    $body = $data | ConvertTo-Json -Depth 5 -Compress
    $null = Invoke-RestMethod "$local/push/gitea-history?ttl=900" -Method Post -ContentType 'application/json; charset=utf-8' -Body $body -MaximumRedirection 0 -TimeoutSec 5
    Write-Output "mine=$($data.mine.Count) open=$($data.open) review=$($data.review.Count)"
} catch {
    Write-Output "Update failed: $($_.Exception.GetType().Name) $($_.Exception.Response.StatusCode)"
    exit 1
}
