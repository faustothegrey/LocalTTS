# Appunti: STT live e VAD

Ultimo aggiornamento: 12 novembre 2026.

## Stato

`./localtts live` acquisisce audio dal microfono, usa Silero VAD v5.1.2 per
individuare il parlato e trascrive con Whisper multilingual small, in italiano
per impostazione predefinita. Il modello Whisper resta caricato per tutta la
sessione mediante `whisper-server` su un socket Unix locale. La trascrizione
viene mostrata dopo una pausa o dopo un segmento lungo; non è una trascrizione
continua parola per parola. Tutta l'elaborazione avviene localmente.

Per riprovare con la headset JBL collegata:

```sh
./localtts live --device 'JBL Tune 520BT' --countdown 3
```

Attendere `[Start speaking]`; Ctrl-C interrompe l'acquisizione. Per elencare i
dispositivi: `./localtts record --list-devices`. Il comando live seleziona il
microfono MacBook di default. Modelli e dipendenze sono descritti nel README.
Silero VAD è disponibile gratuitamente con licenza MIT.

## Prove e risultati

- Senza VAD, Whisper ha prodotto frasi inventate durante il silenzio.
- Con VAD e microfono del Mac, una prova con silenzi non ha prodotto frasi
  inventate durante una pausa di circa dieci secondi. Sono comparsi anche
  puntini, che possono rappresentare pause nel discorso.
- Una prova con registrazione di 3,1 secondi e il precedente caricamento di
  Whisper per ogni segmento ha mostrato circa 5,3 secondi tra ultima voce
  rilevata e testo: circa 0,8 secondi di attesa della pausa e 4,5 di
  trascrizione. È una singola misura su audio registrato.
- Con Whisper precaricato e microfono JBL Tune 520BT, due segmenti terminati
  con una pausa hanno mostrato latenze approssimative di 3,4 e 3,6 secondi
  dall'ultima voce rilevata; circa 2,6–2,8 secondi erano di trascrizione e
  0,8 di attesa della pausa. Sono poche misure, non un benchmark definitivo.
- La prova JBL ha trascritto gran parte del parlato, con alcuni errori e una
  ripetizione. Durante il primo avvio si è verificato un overflow Bluetooth
  durante il conteggio; il buffer di riscaldamento viene ora scartato.

## Da approfondire

Confrontare latenza e accuratezza di `base` e `small` su più frasi e con
entrambi i microfoni; controllare ripetizioni e tagli ai confini dei segmenti;
valutare aggiornamenti parziali durante il parlato e una soglia di pausa più
breve. La latenza mostrata è approssimativa e dipende dalla stima del VAD;
per segmenti spezzati per lunghezza misura dal punto di taglio.

I file di implementazione sono `speech.py` e `live_vad.py`. I modelli e le
compilazioni sono in `vendor/`, escluso da Git, e l'ambiente Python è in
`.venv/`: non sono inclusi in un eventuale commit del progetto. `setup.sh`
compila anche `whisper-server`; il README spiega come scaricare i modelli.
