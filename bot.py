"""Avvisa su Telegram quando su eBay Italia esce un portatile economico."""
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

# --- Impostazioni che puoi cambiare ---
PREZZO_MIN = 10
PREZZO_MAX = 60               # prezzo dell'oggetto, spedizione esclusa
FEEDBACK_MIN_PERCENTO = 97    # percentuale minima di feedback positivi
FEEDBACK_MIN_NUMERO = 10      # numero minimo di feedback del venditore

# --- Segreti: arrivano dalle variabili d'ambiente, mai dal codice ---
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
EBAY_APP_ID = os.environ.get("EBAY_APP_ID", "").strip()
EBAY_CERT_ID = os.environ.get("EBAY_CERT_ID", "").strip()

EBAY = "https://api.ebay.com"
CATEGORIA = "175672"          # Notebook, laptop e portatili
RICERCA = "(notebook, laptop, portatile, macbook, netbook, chromebook)"
PER_RICAMBI = "7000"          # condizione eBay "per parti di ricambio / non funzionante"
FILE_STATO = Path("stato.json")

COMPUTER = re.compile(
    r"\b(laptop|notebook|macbook|chromebook|thinkpad|ideapad|vivobook|netbook|ultrabook"
    r"|(pc|computer) portatile|portatile (pc|computer|hp|asus|acer|lenovo|dell|toshiba))\b")
# "pc" e "computer" da soli non bastano: serve anche un indizio
GENERICO = re.compile(r"\b(pc|computer)\b")
INDIZIO = re.compile(
    r"\b(hp|asus|acer|lenovo|dell|toshiba|fujitsu|samsung|msi|apple|intel|amd|ryzen"
    r"|i[3579]|celeron|pentium|ssd|\d+ ?gb|windows|fisso)\b")
GUASTO = re.compile(
    r"\b(rott[oaie]|guast[oaie]|ricambi?o?|difettos[oaie]|dannegg\w+|non funzion\w+"
    r"|non si accende|non parte|da (riparare|sistemare|aggiustare)|malfunzionant[ei]"
    r"|pezzi|schermo (rotto|crepato)|bloccato|icloud"
    r"|defekt|broken|for parts|not working|pour pi[eè]ces|hors service|no funciona"
    r"|non testat\w+|da revisionare|difetto|bios lock\w*|password bios|as is|spares"
    r"|senza (hard disk|hdd|ssd|ram|schermo|batteria))\b")
SCARTA = re.compile(
    r"\b(sol[oa] (la |il |lo )?(scatol\w+|custodia|caricat\w+|box)|scatola vuota|empty box"
    r"|(laptop|notebook|macbook) (bag|case|sleeve|stand|cover|charger|backpack)"
    r"|per (il |lo )?(pc|laptop|notebook|macbook|computer|portatile)"
    r"|porta ?(pc|laptop|notebook|computer|macbook)"
    r"|giocattolo|bambin[oi]|clementoni|vtech|lisciani|quaderno|taccuino|moleskine|agenda)\b")
ACCESSORIO = re.compile(
    r"\b(borsa|borsetta|scheda madre|motherboard|cerniere?|coperchio|telaio|palmrest|ssd|memoria|custodia|cover|zaino|valigetta|caricat\w+|caricabatter\w+|alimentatore"
    r"|batteria|tastiera|mouse|supporto|base|scatola|box|case|sleeve|schermo|display|ram"
    r"|hard disk|cavo|adattatore|dock\w*|stand|adesiv\w+|sticker\w*|gioco|giochi|cd|dvd"
    r"|libro|webcam|cuffie|monitor|ventola|charger|housse|pochette|tracolla)\b")


class ErroreEbay(Exception):
    """eBay ha rifiutato la richiesta."""


def titolo_valido(titolo):
    t = " ".join(titolo.lower().split())
    trovato = COMPUTER.search(t)
    if not trovato and INDIZIO.search(t):
        trovato = GENERICO.search(t)
    if not trovato or GUASTO.search(t) or SCARTA.search(t):
        return False
    # "Borsa laptop" no, "Laptop HP con borsa" si'
    accessorio = ACCESSORIO.search(t)
    return not (accessorio and accessorio.start() < trovato.start())


def numero(valore):
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def prezzo_di(annuncio):
    return numero((annuncio.get("price") or {}).get("value"))


def annuncio_valido(a):
    prezzo = prezzo_di(a)
    if prezzo is None or not PREZZO_MIN <= prezzo <= PREZZO_MAX:
        return False
    if str(a.get("conditionId")) == PER_RICAMBI:
        return False
    venditore = a.get("seller") or {}
    if (numero(venditore.get("feedbackPercentage")) or 0) < FEEDBACK_MIN_PERCENTO:
        return False
    if (numero(venditore.get("feedbackScore")) or 0) < FEEDBACK_MIN_NUMERO:
        return False
    return titolo_valido(a.get("title", ""))


def carica_stato():
    stato = json.loads(FILE_STATO.read_text()) if FILE_STATO.exists() else {}
    if stato.get("fonte") != "ebay":  # riparte da zero dopo il passaggio da Vinted
        stato = {"fonte": "ebay", "visti": [], "avviato": False, "errore": ""}
    return stato


def salva_stato(stato):
    stato["visti"] = stato["visti"][-3000:]
    FILE_STATO.write_text(json.dumps(stato))


def telegram(testo):
    """Invia un messaggio. Gli errori non mostrano mai il token."""
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": testo}, timeout=20)
    except requests.RequestException as e:
        print("Telegram non raggiungibile:", type(e).__name__)
        return False
    if r.status_code != 200:
        print("Telegram ha risposto con errore", r.status_code)
        return False
    return True


def cerca_annunci():
    """Chiede a eBay i portatili appena messi in vendita."""
    r = requests.post(
        EBAY + "/identity/v1/oauth2/token", auth=(EBAY_APP_ID, EBAY_CERT_ID),
        data={"grant_type": "client_credentials",
              "scope": "https://api.ebay.com/oauth/api_scope"}, timeout=20)
    if r.status_code in (400, 401, 403):
        raise ErroreEbay(f"chiavi non accettate, codice {r.status_code}")
    r.raise_for_status()
    accesso = r.json()["access_token"]

    r = requests.get(
        EBAY + "/buy/browse/v1/item_summary/search",
        headers={"Authorization": "Bearer " + accesso,
                 "X-EBAY-C-MARKETPLACE-ID": "EBAY_IT"},
        params={"q": RICERCA, "category_ids": CATEGORIA, "sort": "newlyListed",
                "limit": 200,
                "filter": f"price:[{PREZZO_MIN}..{PREZZO_MAX}],priceCurrency:EUR,"
                          "buyingOptions:{FIXED_PRICE},deliveryCountry:IT"},
        timeout=30)
    if 400 <= r.status_code < 500:
        raise ErroreEbay(f"ricerca rifiutata, codice {r.status_code}")
    r.raise_for_status()
    return r.json().get("itemSummaries", [])


def messaggio(a):
    prezzo = prezzo_di(a)
    righe = ["💻 " + a["title"], f"💶 {prezzo:.2f} €"]
    opzioni = a.get("shippingOptions") or [{}]
    spedizione = numero((opzioni[0].get("shippingCost") or {}).get("value"))
    if spedizione is None:
        righe[1] += " + spedizione da verificare"
    elif spedizione == 0:
        righe[1] += ", spedizione gratuita"
    else:
        righe[1] += f" + {spedizione:.2f} € spedizione = {prezzo + spedizione:.2f} €"
    if a.get("condition"):
        righe.append("📦 " + a["condition"])
    v = a["seller"]
    righe.append(f"⭐ Venditore: {v['feedbackPercentage']}% positivi "
                 f"({v['feedbackScore']} feedback)")
    righe.append(a.get("itemWebUrl", ""))
    return "\n".join(righe)


def main():
    if not TOKEN or not CHAT_ID:
        sys.exit("Mancano TELEGRAM_TOKEN o TELEGRAM_CHAT_ID")
    if not EBAY_APP_ID or not EBAY_CERT_ID:
        print("In attesa delle chiavi eBay (EBAY_APP_ID e EBAY_CERT_ID)")
        return
    stato = carica_stato()

    try:
        annunci = cerca_annunci()
    except ErroreEbay as e:
        print("Errore eBay:", e)
        # Avvisa una volta sola per ogni tipo di errore
        if stato["errore"] != str(e) and telegram(f"⚠️ Errore eBay: {e}"):
            stato["errore"] = str(e)
            salva_stato(stato)
        return
    except (requests.RequestException, ValueError, KeyError) as e:
        sys.exit(f"eBay non raggiungibile: {type(e).__name__}")
    stato["errore"] = ""

    visti = set(stato["visti"])
    nuovi = [a for a in annunci if a["itemId"] not in visti]
    inviati = 0
    if not stato["avviato"]:
        # Primo avvio: memorizza gli annunci gia' online senza inviarli tutti
        if telegram(f"✅ Bot eBay attivo! Ho letto {len(annunci)} annunci. "
                    f"Ti avviso dei nuovi portatili fino a {PREZZO_MAX} €."):
            stato["avviato"] = True
            stato["visti"] += [a["itemId"] for a in reversed(nuovi)]
    else:
        for a in reversed(nuovi):  # dal piu' vecchio al piu' recente
            if annuncio_valido(a):
                if not telegram(messaggio(a)):
                    continue  # non segnato come visto: riprova al prossimo giro
                inviati += 1
                time.sleep(1)
            stato["visti"].append(a["itemId"])

    salva_stato(stato)
    print(f"Annunci letti: {len(annunci)}, nuovi: {len(nuovi)}, inviati: {inviati}")


if __name__ == "__main__":
    main()
