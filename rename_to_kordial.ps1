$targets = @("app.py", "pipeline.py", "refine.py", "README.md", "static\index.html")
foreach ($file in $targets) {
  if (Test-Path $file) {
    $content = Get-Content $file -Raw -Encoding UTF8
    $updated = $content -replace "Stem Splitter", "Kord-ial" -replace "stem-splitter", "kord-ial"
    Set-Content -Path $file -Value $updated -Encoding UTF8 -NoNewline
    Write-Host "Updated $file"
  }
}
Write-Host "Done renaming references to Kord-ial."
