param([Parameter(Mandatory=$true)][string]$Sandbox, [string]$Src = "C:\Users\tianz\Desktop\love\jasmineskill\priceradar")
# Copies scripts/config/templates into a short-path sandbox (empty artifacts/) and runs the p1-p4 regression set there.
# The real project's artifacts/ is never used by these runs.
$ErrorActionPreference = "Continue"
if (Test-Path $Sandbox) { Remove-Item -Recurse -Force $Sandbox }
New-Item -ItemType Directory -Force $Sandbox | Out-Null
foreach ($d in "scripts","config","templates") {
  robocopy (Join-Path $Src $d) (Join-Path $Sandbox $d) /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
}
New-Item -ItemType Directory -Force (Join-Path $Sandbox "artifacts") | Out-Null
# read-only historical inputs of the replay suites (copied; the originals are only read)
$inputs = @("afh_source", "batch_inputs/afh_import_20261116T033038Z",
  "collect_all_runs/20261119T044711Z_collect_f9ea74", "collect_all_runs/20261118T092219Z_collect_33eb7a",
  "collect_all_runs/20261027T052248Z_collect_134737", "fast_price_visibility_tests/20261119T044700Z",
  "fast_price_batch_runs/20261118T100422Z_live", "card_price_probes/20261118T080343Z_bsk_fullpage",
  "card_price_screen_runs/20261118T081748Z_b913a")
foreach ($i in $inputs) { robocopy (Join-Path $Src "artifacts\$i") (Join-Path $Sandbox "artifacts\$i") /E /NFL /NDL /NJH /NJS /NP | Out-Null }
$env:PYTHONIOENCODING = "utf-8"
$env:PR_TEST_TMP = "C:\PRT"
New-Item -ItemType Directory -Force $env:PR_TEST_TMP | Out-Null
$S = Join-Path $Sandbox "scripts"
$suites = @(
  @("p1 observation stale", "fixtures\bsk_observation_stale_test.py", ""),
  @("p2 promo modal", "fixtures\bsk_promo_modal_test.py", ""),
  @("p3 sku exact", "fixtures\sku_exact_match_test.py", ""),
  @("p4 segment recovery", "fixtures\segment_recovery_test.py", ""),
  @("cooperation sync", "fixtures\bsk_cooperation_sync_test.py", ""),
  @("card occurrence replay", "fixtures\card_occurrence_fix_replay.py", ""),
  @("card price integration", "fixtures\card_price_integration_offline.py", ""),
  @("p5f self-check", "p5f_collect_all_links.py", "--self-check"),
  @("p5g self-check", "p5g_bsk_search_page2_probe.py", "--self-check"),
  @("p5n self-check", "p5n_card_price_screen.py", "--self-check"),
  @("p5p self-check", "p5p_fast_price_batch.py", "--self-check"),
  @("p10 band self-check", "p10_band_report.py", "--self-check"),
  @("sku exact module", "priceradar_sku_exact.py", ""),
  @("model match module", "priceradar_model_match.py", ""),
  @("p5 scan profile (new)", "fixtures\p5_scan_profile_test.py", ""),
  @("p5 perf (new)", "fixtures\p5_perf_test.py", ""),
  @("p5 run pointer R1/R2 (new)", "fixtures\p5_run_pointer_test.py", ""),
  @("p5 fast error evidence (new)", "fixtures\p5_fast_error_evidence_test.py", ""),
  @("p5 page jump P5-2 (new)", "fixtures\p5_page_jump_test.py", ""),
  @("p5 runtime paths (new)", "fixtures\p5_runtime_paths_test.py", "")
)
$rows = @()
foreach ($t in $suites) {
  $file = Join-Path $S $t[1]
  if (-not (Test-Path $file)) { $rows += "SKIP  $($t[0]) (not present)"; continue }
  $log = Join-Path $Sandbox ("log_" + ($t[0] -replace '[^A-Za-z0-9]','_') + ".txt")
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $argList = @("-X","utf8",$file)
  if ($t[2]) { $argList += $t[2] }
  Push-Location $Sandbox
  & python @argList 1> $log 2> "$log.err"
  $code = $LASTEXITCODE
  Pop-Location
  $tail = (Get-Content $log -Tail 3 -Encoding utf8) -join " | "
  $rows += ("{0,-6} {1,-26} {2,5:N0}s  {3}" -f $(if ($code -eq 0) {"PASS"} else {"FAIL:$code"}), $t[0], $sw.Elapsed.TotalSeconds, $tail)
}
$rows | Out-File (Join-Path $Sandbox "SUMMARY.txt") -Encoding utf8
$rows
