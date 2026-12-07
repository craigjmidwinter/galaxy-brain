# ps_lint.ps1 - emit, as JSON on stdout, what the real PowerShell parser thinks of every
# .ps1 this repository ships. Consumed by tests/test_powershell_scripts.py, which is the
# only intended caller; run it by hand if you want the raw report.
#
# PURE ASCII, DELIBERATELY, and for the same reason install.ps1 is: this file is checked by
# the very rule it reports on, so a smart quote here would be the linter failing itself.
#
# Two properties, and they are checked with the tokenizer rather than with a regex because a
# regex cannot tell a comment from a string and the whole point of the second check is that
# distinction:
#
#   parse_errors      the file is syntactically valid PowerShell.
#   nonascii_strings  no STRING LITERAL carries a byte above 0x7F. Comments may - they never
#                     reach a console. A string might, and a legacy Windows code page turns
#                     an em dash inside a refusal into mojibake exactly when somebody is
#                     reading an error. That is install.ps1's stated rule; this generalises
#                     it from that one file to every script, narrowed to the surface that
#                     can actually be printed.

# No parameters on purpose. `pwsh -File` hands every argument through as one string, so a
# comma-separated -Dir arrives as the literal 'install,tests', fails Test-Path, and this
# reports an empty set - a linter that silently checks nothing, which is the exact failure
# tests/install_guard.sh is filed for. The roots are fixed and derived from this file's own
# location, so the script can only ever report on the tree it ships in.

$repo  = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$roots = @((Join-Path $repo 'install'), (Join-Path $repo 'tests'))

$report = @{}

foreach ($d in $roots) {
    if (-not (Test-Path $d)) { continue }
    Get-ChildItem -Path (Join-Path $d '*.ps1') -File | Sort-Object Name | ForEach-Object {
        $path   = $_.FullName
        $tokens = $null
        $errors = $null
        [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors) | Out-Null

        $parseErrors = @()
        foreach ($e in $errors) {
            $parseErrors += ('line {0} col {1}: {2}' -f
                $e.Extent.StartLineNumber, $e.Extent.StartColumnNumber, $e.Message)
        }

        # StringLiteral is 'single quoted'; StringExpandable is "double quoted", including
        # here-strings of both kinds. Those are the tokens whose text can reach a console.
        $offending = @()
        foreach ($t in $tokens) {
            if ($t.Kind -ne 'StringLiteral' -and $t.Kind -ne 'StringExpandable') { continue }
            $chars = $t.Text.ToCharArray() | Where-Object { [int]$_ -gt 127 } | Sort-Object -Unique
            if ($chars.Count -gt 0) {
                $offending += ('line {0}: {1} in {2}' -f
                    $t.Extent.StartLineNumber, ($chars -join ' '), $t.Text.Trim())
            }
        }

        $report[$_.Name] = @{
            parse_errors     = $parseErrors
            nonascii_strings = $offending
        }
    }
}

$report | ConvertTo-Json -Depth 5 -Compress
