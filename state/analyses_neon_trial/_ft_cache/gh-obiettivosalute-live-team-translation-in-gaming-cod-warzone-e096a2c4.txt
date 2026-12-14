# Live team translation in gaming (COD Warzone)

**🇬🇧 English** · [🇮🇹 Italiano](#-italiano)

Real-time translation of in-game voice chat for multilingual squads. `livetrade-cod` listens to your
teammates, shows translated subtitles over the game, can speak the translation in your headset, and
can translate your own voice for them. Everything runs locally on your PC with free models.

- **Any language as yours**: everything is translated into it; teammates who already speak it are
  left untouched and you hear them as they are.
- **Built for game talk**: a hand-written phrasebook of about 120 Warzone callouts in English,
  Spanish, Italian, French and German, plus a glossary of game terms.
- **Low latency**: subtitles about 0.4 s after a teammate stops talking (RTX 5070 Ti, no game running).
- **Two speech recognizers**: Whisper on the GPU, or a lightweight one on the CPU that leaves the GPU
  to the game.
- **Safe for the game**: no DLL injection, no hooks, no memory reading. Windows audio APIs only.
- **Private by default**: nothing leaves your PC unless you tick an explicit opt-in box.

Windows 10/11, NVIDIA GPU recommended. Install: **[download livetrade-cod-setup.exe](https://github.com/obiettivosalute/Live-team-translation-in-gaming-cod-warzone/releases/latest/download/livetrade-cod-setup.exe)** (direct link to the latest
version, also on the Releases page) and run it (or download the ZIP and run `install.bat`), then open **livetrade-cod** from the Start menu or the desktop. The Support tab has a manual, an FAQ and the game settings to change. The interface follows the language you pick as yours: English (default), Italian,
Spanish, French, German, Portuguese, Polish, Russian, Dutch and Turkish. The translations other than
English and Italian were machine-made and have not been reviewed by native speakers: corrections to
`livetrade_cod/lang/*.json` are a good first contribution. The rest of this documentation is in
Italian for now; issues and pull requests in English are welcome. The Python package and commands are named `livetrade-cod` (`python -m livetrade_cod`).

### Code signing policy

Releases are **not signed yet**: Windows SmartScreen may show a warning on first run. The project is applying
for free code signing for open source projects; once accepted, the installer published on the Releases page
will be signed and this will apply:

> Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
> [SignPath Foundation](https://signpath.org)

- **What is signed**: only `livetrade-cod-setup.exe`, built from [`installer/Setup.cs`](installer/Setup.cs) in
  this repository by the [release workflow](.github/workflows/release.yml) on GitHub-hosted runners. Nothing
  built elsewhere is signed.
- **Team roles**: committer, reviewer and approver: [obiettivosalute](https://github.com/obiettivosalute)
  (repository owner). Changes proposed by anyone else arrive as pull requests and are reviewed before merging.
  Every release is approved by hand before signing.
- **Privacy**: see the [privacy policy](PRIVACY.md). This program will not transfer any information to other
  networked systems unless specifically requested by the user or the person installing or operating it,
  except for the downloads listed there (program updates, models, libraries).
- **Uninstall**: Windows Settings › Apps › livetrade-cod › Uninstall.

---

## 🇮🇹 Italiano

Traduzione in tempo reale della chat vocale di gioco per squadre che parlano lingue diverse.
Il programma si chiama `livetrade-cod`; il pacchetto Python e i comandi usano `livetrade_cod` (`python -m livetrade_cod`).

Cattura la chat vocale da un dispositivo audio di Windows, taglia le frasi, riconosce la lingua,
trascrive, traduce e mostra i sottotitoli sopra il gioco. A richiesta dice la traduzione in cuffia e
traduce la tua voce verso i compagni. Tutto in locale, con modelli gratuiti.

Non tocca il processo del gioco: nessuna DLL iniettata, nessun hook, nessuna lettura di memoria.
Usa solo le API audio di Windows (WASAPI).

```
audio ─► VAD (frasi) ─► Whisper ─► glossario ─► frasario │ traduttore ─► sottotitoli, voce, registro
```

![Interfaccia di livetrade-cod](docs/interfaccia.png)

## Cosa fa

- **Interfaccia grafica** con configurazione guidata al primo avvio: lingue, linea audio da usare,
  opzioni, registro delle frasi tradotte. Niente terminale.
- **Qualsiasi lingua come lingua tua**: tutto viene tradotto verso quella, chi la parla già passa
  com'è. Anche l'interfaccia segue la tua lingua: è tradotta in italiano, inglese, spagnolo, francese,
  tedesco, portoghese, polacco, russo, olandese e turco (predefinita: inglese). La voce sintetica esiste per italiano, inglese, spagnolo, francese e portoghese; per le
  altre lingue restano i sottotitoli.

- **Sottotitoli tradotti** in un overlay trasparente sopra il gioco (finestra senza bordi).
- **Voce tradotta in cuffia** (`--speak`) e **voce originale in diretta** (`--passthrough`): chi parla
  già la tua lingua lo senti com'è, chi parla un'altra lingua viene abbassato e sostituito dalla
  traduzione. Dettagli e limiti in [VOCE.md](VOCE.md).
- **Chi sta parlando** (`--speakers`, a scelta): dall'impronta della voce ogni compagno riceve una lettera
  (A, B, C…) nei sottotitoli e una voce sintetica sua, sempre la stessa per tutta la sessione.
- **Senso inverso** (`--mic`): parli nella tua lingua, i compagni sentono una voce sintetica nella loro.
  Con «Auto + la tua voce vera» (`--mic-direct`) chi parla già la tua lingua sente te, non la voce sintetica.
- **Chat del gioco tradotta, Discord con la tua voce**: nel gioco il microfono è `CABLE Output` (ci
  passa solo la voce tradotta), in Discord resta il tuo microfono vero. Le due cose convivono.
- **Frasario di gioco** (`frasari/warzone.toml`): circa 120 frasi ricorrenti in italiano, inglese,
  spagnolo, francese e tedesco con resa fissa. Una frase del frasario non passa dal traduttore: è
  giusta anche col gergo e non costa tempo.
- **Glossario** (`glossaries/warzone.toml`): termini suggeriti al riconoscitore, storpiature note
  corrette, termini che non vanno tradotti.
- **Registro delle sessioni** (`registro/`) e **analisi** (`python -m livetrade_cod analyze`): dice quali
  frasi si ripetono, quali vengono tradotte male o capite male, e prepara i candidati per il frasario.

## Tempi

Misurati su RTX 5070 Ti, modello `large-v3-turbo`, frasi di 3 secondi, senza gioco in esecuzione:

| Stadio | Tempo |
|---|---|
| Attesa del silenzio che chiude la frase (`end_silence_ms`) | 250 ms (400 nelle prove in partita) |
| Riconoscimento, più lingue attese | circa 200 ms |
| Riconoscimento, una sola lingua attesa | circa 130 ms |
| Traduzione Opus-MT su CPU | circa 30 ms |
| Frase del frasario | meno di 1 ms |
| Sintesi del primo pezzo di voce (Kokoro su CPU) | 300-600 ms; 0 se la frase è già stata detta |

Il riconoscimento parte **durante** l'attesa del silenzio (`speculative_ms`): se nessuno riprende a
parlare, il sottotitolo è pronto appena il VAD chiude la frase. Nella prova su file il sottotitolo
esce circa 410 ms dopo la fine del parlato con `end_silence_ms = 400`; senza anticipo erano circa 640.

Una frase del frasario è completa per definizione: se il tentativo anticipato la riconosce, esce subito,
senza aspettare il resto del silenzio (`vad.early_phrasebook`). Nella prova su file l'attesa passa da 256
a 192 ms. Se chi parlava riprende, il seguito è trattato come una frase nuova.

### Modo a flusso (alternativo, a scelta)

Di norma il programma traduce **a frase intera**: aspetta che chi parla si fermi. Con il modo **a flusso**
(`--mode flusso`, voce «Modo» nell'interfaccia, oppure `[stream] enabled = true`) la traduzione esce a pezzi
mentre la frase è ancora in corso. Il metodo è quello di whisper_streaming (LocalAgreement-2): ogni
`stream.interval_ms` (600) la frase in corso viene ritrascritta, e le parole su cui due trascrizioni di
fila concordano sono stabili; appena chiudono una clausola (virgola, punto) vengono tradotte e dette.
Alla chiusura della frase il sottotitolo mostra la traduzione intera e la voce dice solo la coda.

Prova su file, frase spagnola di 7,8 secondi in tre clausole: i primi due pezzi sono usciti dopo 2,7 e
5,1 secondi di parlato; nel modo a frase intera tutto esce dopo la fine. Sulle frasi corte (una sola
clausola) i due modi si comportano allo stesso modo.

Cosa costa: una trascrizione ogni 600 ms invece di una per frase (GPU contesa con il gioco), pezzi tradotti
con meno contesto, e nessun filtro sulla confidenza per i pezzi in corso (la conferma è la concordanza
tra due trascrizioni). In partita non è ancora stato misurato.

Con Warzone in esecuzione la GPU è contesa: nella prima sessione reale riconoscimento e traduzione
(allora entrambi su GPU) sono saliti a 260 e 270 ms di mediana. Per questo ora il traduttore gira su
CPU. Quanto guadagna in partita va ancora misurato: il programma registra i tempi frase per frase.

## Due riconoscitori

| | Opzione 1: Whisper (predefinita) | Opzione 2: Parakeet (`--asr parakeet`) |
|---|---|---|
| Dove gira | GPU NVIDIA, circa 1,5 GB di memoria video | CPU, 4 thread; la GPU resta tutta al gioco |
| Tempo per una frase di 3 s (PC fermo) | circa 200 ms con più lingue, 130 con una | circa 90-150 ms |
| Lingue | 99 | 25 europee (it, en, es, fr, de, pt...) |
| Lingua della frase | riconosciuta dall'audio | dedotta dal testo: meno sicura su frasi di 1-2 parole |
| Termini di gioco | suggeriti al modello (`hotwords`) | nessun suggerimento: sui file di prova "gulag" e "UAV" in spagnolo escono storpiati |

Per l'opzione 2: `pip install -r requirements-parakeet.txt`, poi `--asr parakeet` oppure
`backend = "parakeet"` in `[asr]`. Al primo avvio scarica il modello (alcune centinaia di MB). I tempi sono misurati senza
gioco: con Warzone in esecuzione Whisper rallenta perché la GPU è contesa, Parakeet dipende da quanti
core lascia liberi il gioco. Quale dei due renda meglio in partita va misurato sul proprio PC:
il riepilogo a fine sessione e `python -m livetrade_cod analyze` danno i numeri per confrontarli.

## Installazione (Windows 10/11, GPU NVIDIA)

Prima di tutto aggiorna il driver NVIDIA.

### Con il programma di installazione (consigliato)

1. **[Scarica livetrade-cod-setup.exe](https://github.com/obiettivosalute/Live-team-translation-in-gaming-cod-warzone/releases/latest/download/livetrade-cod-setup.exe)** (download diretto dell'ultima versione; lo trovi anche
   nella pagina **Releases** del progetto) ed eseguilo. Non chiede i permessi di amministratore: installa
   in `%LOCALAPPDATA%\Programs\livetrade-cod`. Il file è piccolo (circa 400 KB) perché non contiene il
   programma: lo scarica lui. Per farlo installare a qualcun altro basta passargli questo file o questo
   link; serve la connessione a internet.
2. Il programma scarica i file dal repository, prepara Python e le librerie (alcuni gigabyte, qualche
   minuto), crea i collegamenti nel menu Start e sul desktop e registra **livetrade-cod** tra le app di
   Windows. Se manca un Python adatto (3.11, 3.12 o 3.13) prova a installare Python 3.12 con winget.
3. Per toglierlo: Impostazioni di Windows › App › livetrade-cod › Disinstalla. Chiede se conservare
   registro e impostazioni. I modelli scaricati da Hugging Face restano nella sua cartella di cache
   (`%USERPROFILE%\.cache\huggingface`).

L'eseguibile non è ancora firmato (vedi [Code signing policy](#code-signing-policy) e l'[informativa sulla privacy](PRIVACY.md)): al primo avvio Windows SmartScreen può mostrare un avviso («Ulteriori
informazioni» › «Esegui comunque»). Se qualcosa va storto il resoconto è in
`%TEMP%\livetrade-cod-setup.log`.

### A mano, dallo ZIP

1. Installa [Python 3.12](https://www.python.org/downloads/windows/) spuntando "Add python.exe to PATH"
   (vanno bene 3.11, 3.12 e 3.13; oppure lascia che ci provi `install.bat`).
2. Scarica il progetto (pulsante verde **Code › Download ZIP** su GitHub) ed estrailo.
3. Doppio clic su `install.bat`. Alla fine deve comparire `GPU: ok` e sul desktop il collegamento
   **livetrade-cod**.

### Primo avvio

Apri **livetrade-cod**: la configurazione guidata chiede le lingue, propone la linea audio libera da
dedicare alla chat vocale e, nell'ultima pagina, dice cosa impostare in Warzone (uscita della chat
vocale, microfono, finestra senza bordi). Se sul PC non c'è un'uscita libera, un pulsante scarica
VB-CABLE dal sito ufficiale e ne apre l'installatore (serve la conferma da amministratore di Windows e
un riavvio). Al primo avvio vengono scaricati i modelli da Hugging Face (circa 1,6 GB per Whisper, 80 MB
per coppia di lingue, 340 MB per la voce).

La scheda **Supporto** contiene le istruzioni per il gioco aggiornate alle tue scelte, il manuale d'uso,
le domande frequenti e il pulsante per controllare gli aggiornamenti. I testi sono in
`livetrade_cod/help/<lingua>.json`, uno per ognuna delle 10 lingue dell'interfaccia.

Senza GPU: `--compute cpu --model small` (non regge il tempo reale su frasi lunghe).

### Per chi pubblica: creare il programma di installazione

`installer\build.bat` compila `installer/Setup.cs` con il compilatore C# incluso in Windows e produce
`dist\livetrade-cod-setup.exe`, da allegare a una Release. Nel repository non c'è nessun eseguibile.
Il programma di installazione non contiene il programma: scarica sempre l'ultima versione dal ramo
`main`, quindi non va ricompilato a ogni versione. Opzioni: `/silent`, `/dir <cartella>`,
`/source <cartella>` (file locali invece del download), `/nodesktop`, `/uninstall`, `/keepdata`.
`Avvia livetrade-cod.exe` è solo un programma di avvio con l'icona, compilato sul PC dell'utente da
`install.bat`.

### Finestra, area di notifica, modifiche al volo

- **Area di notifica**: la prima volta che chiudi la finestra il programma chiede se deve restare attivo in
  background vicino all'orologio (clic sull'icona per riaprirlo, tasto destro › Esci per chiuderlo; dal menu si
  può anche avviare e fermare la traduzione) oppure chiudersi del tutto. Con «Non chiedermelo più» la risposta
  vale per sempre; si cambia dalla scheda Supporto, dove si può anche farsi rifare la domanda.
- **Barra delle applicazioni**: il programma compare con la sua icona, non con quella di Python, e fissandolo
  alla barra il collegamento riapre livetrade-cod (`livetrade_cod/winshell.py`).
- **Una sola finestra**: aprendo il programma una seconda volta non nasce una seconda icona: torna in primo piano
  la finestra già aperta.
- **Versione**: è scritta nell'intestazione accanto al nome (es. `v0.10.7`), nel titolo della finestra e passando
  il mouse sull'icona vicino all'orologio.
- **Modifiche a traduzione in corso**: il motore legge le scelte all'avvio. Se ne cambi una mentre traduce compare
  «Applica modifiche»: il motore si ferma e riparte da solo con le scelte nuove (qualche secondo, il tempo di
  ricaricare i modelli). La propria lingua si cambia solo a traduzione ferma.
- **Donazioni**: la riga in fondo alla finestra apre la pagina di PayPal con l'importo scelto (1, 5, 10 € o libero).
  Destinatario e importi sono in `livetrade_cod/helptext.py`.
- **Grafica**: tema in `livetrade_cod/theme.py`; le due illustrazioni in `livetrade_cod/assets/` (operatore con le
  cuffie, equipaggiamento) sono state generate apposta per il progetto e raffigurano soggetti generici.

## Uso da terminale

```
python -m livetrade_cod devices                      elenco dei dispositivi audio
run.bat --file samples\en_gaming.wav --languages en --target it --no-overlay     prova senza dispositivi
run.bat --languages en,es,it --target it --show-latency                          sottotitoli
run.bat --device 1 --languages en,es,it --target it --speak --passthrough        voce + originale in diretta
python -m livetrade_cod analyze                      analisi del registro
```

`--languages` sono le lingue attese nel party. Metti anche la tua (`it`) se qualcuno la parla: quelle
frasi non vengono tradotte né dette. Con una sola lingua il riconoscimento è più veloce.

**Lingua fuori elenco.** Se un compagno parla una lingua che non hai messo in elenco e il riconoscitore la
sente in modo netto (`asr.outside_prob`, 0.8, su almeno 0,6 s di audio), la frase non viene più forzata su
una delle lingue attese: viene tradotta da quella lingua, se esiste il modello, e nel riquadro compare
l'avviso di aggiungerla. Il modello viene caricato in sottofondo, quindi la prima frase resta non tradotta.
Provato con un file spagnolo senza lo spagnolo in elenco; non ancora in partita.

### Solo le voci, non gli spari

In Warzone: Impostazioni > Audio > dispositivo di uscita della chat vocale = un'uscita che non usi
(nelle prove: S/PDIF) oppure `CABLE Input` di [VB-CABLE](https://vb-audio.com/Cable/). Il programma
cattura quell'uscita (`--device`), il gioco resta sulle cuffie. Warzone va in **finestra senza bordi**:
in schermo intero esclusivo l'overlay non si vede.

## Migliorare la traduzione giocando

1. Gioca. Ogni sessione scrive `registro/AAAA-MM-GG_HHMMSS.jsonl` (solo testo, niente audio): per ogni
   frase anche la lingua sentita dal riconoscitore e cosa ne ha fatto la voce (detta, in ritardo, incerta).
   Una sessione senza frasi non lascia file.
2. `python -m livetrade_cod analyze` scrive `registro/analisi.md` e `registro/candidati.toml`.
3. Correggi a mano le rese in `candidati.toml` e copia quelle buone in `frasari/warzone.toml`;
   aggiungi a `glossaries/warzone.toml` i termini storpiati.

Non è addestramento di un modello: frasario e glossario crescono con ciò che in partita si dice
davvero. Per condividere ciò che hai raccolto vedi [CONTRIBUTING.md](CONTRIBUTING.md).

### Invio automatico (facoltativo) e dati raccolti

L'interfaccia ha una spunta «invia automaticamente a fine sessione» (scheda Condivisione, e nella
configurazione guidata). **È spenta finché non la metti tu.** Senza spunta il programma non invia
niente a nessuno.

- **Cosa parte**: frase riconosciuta, traduzione, lingua, direzione, percorso usato (frasario o
  traduttore), quante volte è comparsa, confidenza media, versione del programma. La scheda
  Condivisione mostra in anteprima il contenuto esatto.
- **Cosa non parte**: audio, orari, nomi di dispositivi o utenti, dati del PC.
- **Dove va**: al servizio di raccolta del progetto (`livetrad-raccolta.livetrad.workers.dev`, codice
  in [`server/`](server/)), gestito da chi mantiene questo repository. Il servizio non salva
  l'indirizzo IP né l'ora di arrivo, solo il giorno.
- **A cosa serve**: trovare le frasi che si ripetono e quelle tradotte male, per ampliare frasario e
  glossario. Le frasi utili finiscono, corrette a mano, nei file pubblici di questo repository.
- **Attenzione**: sono trascrizioni di ciò che dicono anche i tuoi compagni di squadra.
- **Cancellazione**: i contributi sono anonimi, quindi non è possibile risalire a quelli di una
  singola persona. Se vuoi far rimuovere una frase precisa, apri una issue indicandola.
- **Per non inviare mai**: lascia la spunta vuota, oppure metti `share_url = ""` in `config.toml`.
- **Per chi gestisce la raccolta**: con la variabile d'ambiente `LIVETRADE_ADMIN_TOKEN` impostata,
  all'apertura l'interfaccia scarica i contributi nuovi in `contributi/` e scrive nel riquadro quanti sono.

*English: sharing is off unless you tick the opt-in box. If you do, only aggregated text (recognized
phrase, translation, language, count, average confidence) is sent at the end of a session to the
project's collection service. No audio, timestamps, device names or IP addresses are stored.*

## Aggiornamenti

All'apertura l'interfaccia controlla il repository del progetto.

- **Traduzioni** (frasario e glossario): se sono cambiate vengono scaricate da sole. È così che le
  correzioni nate dalle frasi raccolte arrivano a tutti senza reinstallare niente. Valgono dal
  successivo avvio della traduzione.
- **Programma**: se c'è una versione più recente compare, sopra le schede e quindi in ogni pagina, una
  striscia «È disponibile la versione X (hai la Y)» con il pulsante **Aggiorna**; se la finestra è chiusa
  nell'area di notifica l'avviso esce anche lì. Il programma non si aggiorna mai da solo. L'aggiornamento scarica i file dal repository, reinstalla le
  dipendenze e riavvia l'interfaccia.
- **Cosa non viene mai toccato**: registro, impostazioni, `config.toml` e `frasari/personale.toml`.
- **A mano**: scheda Supporto › «Controlla aggiornamenti». Dopo un aggiornamento anche la versione
  mostrata tra le app di Windows viene portata a quella nuova.

Le tue frasi mettile in `frasari/personale.toml` (stesso formato del frasario): si sommano a quelle
del progetto, a parità di frase vince la tua resa, e gli aggiornamenti non le sovrascrivono.

Per chi pubblica una versione: aumentare il numero in `livetrade_cod/__init__.py`, `pyproject.toml` e
`version.json`; se cambiano frasario o glossario, cambiare anche `data_version` in `version.json`.

## Regolazioni principali (`config.toml`, copia di `config.example.toml`)

- `vad.end_silence_ms` (250): silenzio che chiude la frase. Più basso anticipa, ma spezza le frasi.
- `vad.speculative_ms` (180): silenzio dopo cui parte il riconoscimento anticipato. 0 lo spegne
  (meno lavoro per la GPU, sottotitolo più tardi).
- `vad.early_phrasebook` (true): le frasi del frasario escono senza aspettare la fine del silenzio.
- `stream.enabled` (false): modo a flusso, vedi sopra. `stream.interval_ms`, `min_words`, `max_words`.
- `speech.prewarm_phrasebook` (true): all'avvio prepara la voce delle frasi del frasario (vedi VOCE.md).
- `asr.languages`: lingue attese. `asr.target_bias` (2): nel dubbio vince la tua lingua.
- `translate.device` (`cpu`): `cuda` solo se la CPU è il collo di bottiglia.
- `translate.backend`: `opus` (veloce) o `madlad` (più fedele, 3 GB, più lento).
- `repair.min_confidence`: scarta le frasi capite male.
- `speech.short_min_confidence` (0.6): soglia per dire a voce le frasi fino a `short_max_words` (4) parole.
  Le frasi del frasario usano la soglia normale (`speech.min_confidence`, 0.5).

## Limiti noti

- Più persone che parlano insieme finiscono nella stessa frase: non c'è separazione dei parlanti.
- Dialetti e gergo stretto vengono capiti male dal riconoscitore; il frasario aiuta solo sulle frasi
  che contiene.
- Il frasario è scritto a mano e non è stato rivisto da madrelingua di tutte le lingue.
- I segnaposto che proteggono i termini rompono a volte l'articolo ("all'gulag").
- I modelli di traduzione sono conversioni CTranslate2 di Opus-MT pubblicate da terzi su Hugging Face
  (`Sams200/...`, `gaudi/...`): un repo può sparire. In `[translate.models]` si può indicare una
  cartella locale.
- Overlay, cattura e riproduzione sono stati provati su un solo PC.

## Sviluppo

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest
```

Moduli: `audio.py` (sorgenti), `vad.py` (frasi), `asr.py` (Whisper), `glossary.py`, `phrasebook.py`,
`asr_parakeet.py` (riconoscitore leggero), `translate.py`, `pipeline.py` (motore condiviso tra le due direzioni), `tts.py` e `speech.py` (voce),
`overlay.py`, `registry.py` (registro e analisi), `share.py` (invio facoltativo), `gui.py` e
`theme.py` (interfaccia), `update.py` (aggiornamenti), `cable.py` (installazione di VB-CABLE), `cli.py`.

## Licenze

Codice: Apache-2.0. I modelli non sono inclusi e vengono scaricati al primo avvio: Whisper,
faster-whisper, Silero VAD (MIT); Parakeet TDT 0.6B v3 (CC-BY-4.0), `onnx-asr` (MIT), `lingua` (Apache-2.0); Opus-MT (Apache-2.0 per i modelli Helsinki-NLP, CC-BY-4.0 per le
conversioni `Sams200`); Kokoro-82M (Apache-2.0), `kokoro-onnx` (MIT); WeSpeaker ResNet34 per l'impronta della voce (CC-BY-4.0, scaricato
solo se attivi «Riconosci chi parla»). La voce usa eSpeak NG (GPL-3.0)
come libreria esterna installata da pip, non distribuita con questo progetto. PySide6 è LGPL.
VB-CABLE è un prodotto VB-Audio, da installare a parte.
