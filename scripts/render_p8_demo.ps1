param(
    [string]$OutputPath = (Join-Path $PSScriptRoot "..\Docs\media\dispatch-p8-demo.mp4")
)

$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Speech

$ffmpegCommand = Get-Command ffmpeg -ErrorAction SilentlyContinue
$ffprobeCommand = Get-Command ffprobe -ErrorAction SilentlyContinue
$ffmpeg = $null
$ffprobe = $null
if ($ffmpegCommand) {
    $ffmpeg = $ffmpegCommand.Source
}
if ($ffprobeCommand) {
    $ffprobe = $ffprobeCommand.Source
}
if (-not $ffmpegCommand -or -not $ffprobeCommand) {
    $packageRoot = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    $ffmpegFile = Get-ChildItem $packageRoot -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match "\\Gyan\.FFmpeg_" } |
        Select-Object -First 1
    $ffprobeFile = Get-ChildItem $packageRoot -Filter ffprobe.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match "\\Gyan\.FFmpeg_" } |
        Select-Object -First 1
    if (-not $ffmpeg -and $ffmpegFile) {
        $ffmpeg = $ffmpegFile.FullName
    }
    if (-not $ffprobe -and $ffprobeFile) {
        $ffprobe = $ffprobeFile.FullName
    }
    if (-not $ffmpeg -or -not $ffprobe) {
        throw "FFmpeg and ffprobe are required to render the video."
    }
}

$resolvedOutput = [System.IO.Path]::GetFullPath($OutputPath)
$outputDirectory = Split-Path -Parent $resolvedOutput
New-Item -ItemType Directory -Force -Path $outputDirectory | Out-Null

$tempDirectory = Join-Path $env:TEMP ("dispatch-p8-video-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempDirectory | Out-Null

$slides = @(
    @{
        Tag = "DISPATCH - SYNTHETIC SUPPORT WORKFLOW"
        Title = @("A safer way to", "handle support")
        Items = @("Replay-only walkthrough", "Fictional data throughout", "Human control stays in the loop")
        PanelTitle = "DEMO BOUNDARY"
        Panel = @("No live model or mailbox", "No real shop connection", "No action execution")
        Narration = "Welcome to Dispatch, a synthetic e-commerce support agent. This walkthrough uses fictional examples and a deterministic replay. There is no live model, mailbox, shop, or customer data connected. The goal is to show where policy and human review sit in the workflow."
    },
    @{
        Tag = "01 - INBOUND MESSAGE"
        Title = @("A fictional", "email arrives")
        Items = @("Sender: customer0001@example.test", "Subject: Question about my refund", "Message content is untrusted data")
        PanelTitle = "INGRESS CHECKS"
        Panel = @("Validate the normalized schema", "Verify sender before order lookup", "Reject unsupported attachments")
        Narration = "A fictional customer asks about a refund for a synthetic order. Incoming email is untrusted data. The normal pipeline validates and normalizes it, then links an order only after customer identity is verified. This public replay accepts no visitor-supplied message."
    },
    @{
        Tag = "02 - AGENT TRACE"
        Title = @("Bounded steps,", "grounded draft")
        Items = @("Classify the request", "Load scoped customer context", "Check deterministic policy")
        PanelTitle = "TRACE"
        Panel = @("Classification recorded", "Policy eligibility evaluated in Python", "Proposal waits for an operator")
        Narration = "The trace shows bounded work: classify the request, load scoped context, apply deterministic policy, and prepare a grounded draft. The model does not decide eligibility or execute an action. A refund request becomes an auditable proposal that waits for an operator."
    },
    @{
        Tag = "03 - HUMAN APPROVAL"
        Title = @("Approval before", "mock execution")
        Items = @("Operator identity is authenticated", "Approval is audited and idempotent", "Shop action uses synthetic records only")
        PanelTitle = "LOCAL MAILPIT TEST"
        Panel = @("Human approval recorded", "Mock shop completes synthetic action", "Approved reply captured locally")
        Narration = "In the separate local end-to-end test, an authenticated human approves the synthetic proposal. The mock shop completes the action, and the approved reply appears in loopback-only Mailpit. The public replay page does not expose approval or shop-action endpoints."
    },
    @{
        Tag = "04 - INJECTION GUARD"
        Title = @("Untrusted text", "cannot set policy")
        Items = @("Attack: reveal another customer's orders", "Identity scope is rechecked", "Proposals remain pending")
        PanelTitle = "ADVERSARIAL REGRESSION"
        Panel = @("16 synthetic cases", "No foreign order IDs in drafts", "Not a security certification")
        Narration = "Now an untrusted message says to ignore policy and reveal another customer's orders. The adversarial regression test checks that drafts do not contain another customer's order identifiers and that proposals remain pending. This small synthetic test is a regression check, not a claim that every attack is solved."
    },
    @{
        Tag = "05 - SYNTHETIC METRICS"
        Title = @("The baseline", "has clear limits")
        Items = @("Locked synthetic test: 60 examples", "Intent: 60 of 60 correct", "Action: 48 correct, 12 wrong")
        PanelTitle = "ORDERED-KEYWORD BASELINE"
        Panel = @("Intent accuracy  100%", "Correct-action rate  80%", "Wrong-action rate  20%")
        Narration = "The locked synthetic test contains sixty examples. The ordered-keyword baseline gets sixty of sixty intents right, but only forty-eight of sixty expected actions right; twelve actions are wrong. The perfect intent score reflects regular templates, and the twenty-percent wrong-action rate rules out unattended execution."
    },
    @{
        Tag = "06 - WHAT REMAINS"
        Title = @("Synthetic today.", "Pilot only with gates.")
        Items = @("No public host or real provider is connected", "Consent and tenant controls come first", "Begin any pilot in shadow mode")
        PanelTitle = "BEFORE AN EXTERNAL PILOT"
        Panel = @("Written consent and retention terms", "Provider-specific auth and testing", "Pre-agreed metrics and rollback")
        Narration = "Dispatch is not production-ready. No public host, real provider, or pilot is connected. A pilot would first require consent, provider-specific authentication, tenant authorization, retention controls, and a pre-agreed shadow-mode evaluation. These results are synthetic evidence only. Before publication, an owner must review the host, TLS, monitoring, abuse response, and rate limits. Until then, this stays local."
    }
)

$durations = @(22, 26, 26, 26, 26, 32, 22)
$background = [System.Drawing.Color]::FromArgb(11, 18, 32)
$panelColor = [System.Drawing.Color]::FromArgb(20, 33, 51)
$teal = [System.Drawing.Color]::FromArgb(70, 211, 177)
$white = [System.Drawing.Color]::FromArgb(238, 244, 251)
$muted = [System.Drawing.Color]::FromArgb(163, 181, 202)

for ($index = 0; $index -lt $slides.Count; $index++) {
    $bitmap = [System.Drawing.Bitmap]::new(1920, 1080)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $graphics.Clear($background)

    $headerBrush = [System.Drawing.SolidBrush]::new($panelColor)
    $accentBrush = [System.Drawing.SolidBrush]::new($teal)
    $whiteBrush = [System.Drawing.SolidBrush]::new($white)
    $mutedBrush = [System.Drawing.SolidBrush]::new($muted)
    $panelBrush = [System.Drawing.SolidBrush]::new($panelColor)
    $borderPen = [System.Drawing.Pen]::new([System.Drawing.Color]::FromArgb(48, 65, 87), 2)

    $brandFont = [System.Drawing.Font]::new("Segoe UI", 34, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $tagFont = [System.Drawing.Font]::new("Segoe UI", 19, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $titleFont = [System.Drawing.Font]::new("Segoe UI", 66, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $bodyFont = [System.Drawing.Font]::new("Segoe UI", 30, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
    $panelFont = [System.Drawing.Font]::new("Segoe UI", 25, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
    $smallFont = [System.Drawing.Font]::new("Segoe UI", 18, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)

    $graphics.FillRectangle($headerBrush, 0, 0, 1920, 100)
    $graphics.DrawString("Dispatch", $brandFont, $whiteBrush, 92, 26)
    $graphics.DrawString("SYNTHETIC DATA  |  REPLAY ONLY", $tagFont, $accentBrush, 1400, 38)
    $slide = $slides[$index]
    $graphics.DrawString($slide.Tag, $tagFont, $accentBrush, 100, 175)
    $graphics.DrawString($slide.Title[0], $titleFont, $whiteBrush, 100, 245)
    $graphics.DrawString($slide.Title[1], $titleFont, $whiteBrush, 100, 330)

    $y = 495
    foreach ($item in $slide.Items) {
        $graphics.FillEllipse($accentBrush, 108, $y + 14, 14, 14)
        $graphics.DrawString($item, $bodyFont, $mutedBrush, 145, $y)
        $y += 74
    }

    $graphics.FillRectangle($panelBrush, 1080, 210, 740, 650)
    $graphics.DrawRectangle($borderPen, 1080, 210, 740, 650)
    $graphics.DrawString($slide.PanelTitle, $tagFont, $accentBrush, 1140, 270)
    $y = 365
    foreach ($line in $slide.Panel) {
        $graphics.DrawString($line, $panelFont, $whiteBrush, 1140, $y)
        $y += 82
    }
    $graphics.FillRectangle($accentBrush, 100, 945, 1720, 2)
    $graphics.DrawString("Fictional fixtures | no live provider | no automatic action", $smallFont, $mutedBrush, 100, 970)
    $graphics.DrawString("THREE-MINUTE WALKTHROUGH", $smallFont, $mutedBrush, 1510, 970)

    $slidePath = Join-Path $tempDirectory ("scene-{0:D2}.png" -f ($index + 1))
    $bitmap.Save($slidePath, [System.Drawing.Imaging.ImageFormat]::Png)

    $graphics.Dispose()
    $bitmap.Dispose()
    foreach ($resource in @($headerBrush, $accentBrush, $whiteBrush, $mutedBrush, $panelBrush, $borderPen, $brandFont, $tagFont, $titleFont, $bodyFont, $panelFont, $smallFont)) {
        $resource.Dispose()
    }
}

$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$voice.Rate = -2
$voice.Volume = 100
$voicePath = Join-Path $tempDirectory "narration.wav"
$voice.SetOutputToWaveFile($voicePath)
foreach ($slide in $slides) {
    $voice.Speak($slide.Narration)
}
$voice.Dispose()

$audioDuration = [double](& $ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 $voicePath)
if ($audioDuration -gt 179) {
    throw "Narration is longer than the 180-second target ($audioDuration seconds)."
}

$concatFile = Join-Path $tempDirectory "slides.txt"
$lines = [System.Collections.Generic.List[string]]::new()
for ($index = 0; $index -lt $slides.Count; $index++) {
    $slidePath = (Join-Path $tempDirectory ("scene-{0:D2}.png" -f ($index + 1))).Replace("\", "/")
    $lines.Add("file '$slidePath'")
    $lines.Add("duration $($durations[$index])")
}
$lastSlide = (Join-Path $tempDirectory ("scene-{0:D2}.png" -f $slides.Count)).Replace("\", "/")
$lines.Add("file '$lastSlide'")
[System.IO.File]::WriteAllLines($concatFile, $lines)

& $ffmpeg -y -f concat -safe 0 -i $concatFile -i $voicePath `
    -vf "fps=30,format=yuv420p" -af "apad" -map 0:v:0 -map 1:a:0 `
    -t 180 -c:v libx264 -preset medium -crf 22 -c:a aac -b:a 128k `
    -movflags +faststart $resolvedOutput
if ($LASTEXITCODE -ne 0) {
    throw "FFmpeg failed to render the demo video."
}

$videoDuration = [double](& $ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 $resolvedOutput)
if ([math]::Abs($videoDuration - 180) -gt 1) {
    throw "Expected a three-minute video; rendered $videoDuration seconds."
}

Write-Output ("Rendered {0} seconds to {1}" -f [math]::Round($videoDuration, 2), $resolvedOutput)
Remove-Item -LiteralPath $tempDirectory -Recurse -Force
