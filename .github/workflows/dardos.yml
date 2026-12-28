name: Bot de dardos

on:
  schedule:
    - cron: "0 8 * * *"   # una vez al día, 08:00 UTC
  workflow_dispatch:
    inputs:
      modo:
        description: "Qué ejecutar"
        type: choice
        default: avisos
        options: [avisos, prueba, partidos, mercados]

permissions:
  contents: write

concurrency:
  group: bot-dardos

jobs:
  bot:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: dardos
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - name: Ejecutar
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          DARTS_API_KEY: ${{ secrets.DARTS_API }}
          ODDSSOCKET_API_KEY: ${{ secrets.ODDSSOCKET_API_KEY }}
          MODO: ${{ inputs.modo }}
        run: |
          case "$MODO" in
            prueba|partidos|mercados) python bot.py "--$MODO" ;;
            *) python bot.py ;;
          esac
      - name: Guardar historial
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add -A .
          git diff --cached --quiet || (git commit -m "Actualiza datos del bot de dardos" && git pull --rebase && git push)
