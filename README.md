# PantallaExtra

Usa tu **iPad Pro como segundo monitor de Windows**: una pantalla extendida de verdad,
donde puedes arrastrar ventanas, que responde a tus toques y al Apple Pencil (con presión
e inclinación).

- **Cable USB‑C** (recomendado): la conexión más fluida, hasta 120 Hz, unos pocos
  milisegundos de retraso, y el iPad se carga mientras lo usas.
- **Wi‑Fi**: sin cables, en la misma red. Va bien con un router de 5 GHz o Wi‑Fi 6.

> **¿Y Bluetooth?** No sirve para esto: Bluetooth transmite como máximo ~2 Mbps, y una
> imagen fluida necesita entre 20 y 50 Mbps. Por eso la app usa USB‑C o Wi‑Fi.

Son dos partes:

| Dónde | Qué es |
|---|---|
| iPad | La app **PantallaExtra** (muestra la imagen y envía los toques) |
| PC con Windows 10/11 | El programa **PantallaExtra.exe** (crea la pantalla virtual, la captura y la envía) |

---

## Lo que necesitas

- iPad Pro con iPadOS 17 o más nuevo.
- PC con Windows 10 u 11 de 64 bits. Una tarjeta de video NVIDIA, AMD o Intel de los
  últimos años hace que vaya mucho más fluido (si no hay, usa el procesador).
- Un cable USB‑C que transmita datos (no solo carga). Con una PC que solo tiene USB‑A,
  sirve un cable USB‑A a USB‑C.
- Una cuenta de Apple (la normal, gratis) para instalar la app en el iPad.

---

## 1. Descargar los archivos

Los archivos se compilan solos en GitHub (el iPad necesita compilarse en una Mac, y
GitHub presta una gratis).

- En la página del proyecto, entra a **Releases** y descarga de la versión más nueva:
  - `PantallaExtra.ipa` (app del iPad)
  - `PantallaExtra-Windows.zip` (programa de la PC)
- Si no hay Releases: pestaña **Actions** → la compilación más reciente con ✓ verde →
  abajo, en **Artifacts**, descarga `PantallaExtra-iPad` y `PantallaExtra-Windows`
  (vienen en .zip: descomprímelos).

## 2. Preparar la PC

1. **Controlador de pantalla virtual (Parsec VDD)**. Es lo que hace que Windows "vea"
   un monitor más. Descárgalo e instálalo:
   [parsec-vdd-0.45.0.0.exe](https://builds.parsec.app/vdd/parsec-vdd-0.45.0.0.exe)
   (proyecto: [github.com/nomi-san/parsec-vdd](https://github.com/nomi-san/parsec-vdd)).
2. **Componentes de Apple para el cable USB‑C**. Instala
   [Dispositivos Apple](ms-windows-store://pdp/?productid=9NP83LWLPZ9K) desde la
   Microsoft Store, o iTunes. (Si vas a usar Sideloadly en el paso 3, este te pide iTunes
   e iCloud *de la web de Apple*; con eso ya basta.)
3. Descomprime `PantallaExtra-Windows.zip` en una carpeta (por ejemplo, en Documentos) y
   abre **PantallaExtra.exe**.
   - Si aparece "Windows protegió su PC": **Más información** → **Ejecutar de todas formas**
     (pasa con todos los programas que no están firmados por una empresa).
   - Si el Firewall pregunta, permite el acceso en **redes privadas** (necesario para Wi‑Fi).

La ventana del programa muestra con ✓ o ✗ si el controlador, los componentes de Apple y el
codificador de video están listos.

## 3. Instalar la app en el iPad (con Sideloadly)

Apple solo deja instalar apps fuera de la App Store firmándolas con tu cuenta. Sideloadly
lo hace desde Windows:

1. Descarga e instala [Sideloadly](https://sideloadly.io) en la PC.
2. Conecta el iPad con el cable. En el iPad toca **Confiar** y escribe tu código.
3. Abre Sideloadly, arrastra `PantallaExtra.ipa`, escribe tu cuenta de Apple y pulsa **Start**.
   (Conviene usar una cuenta de Apple secundaria si prefieres no poner la principal.)
4. En el iPad:
   - **Ajustes → Privacidad y seguridad → Modo de desarrollador**: actívalo y reinicia.
     (La opción aparece después de intentar instalar la primera app.)
   - **Ajustes → General → VPN y gestión de dispositivos** → tu cuenta → **Confiar**.

> **Cada 7 días** hay que volver a firmar la app con una cuenta gratuita (en Sideloadly,
> el mismo botón Start; no se pierde nada). Sideloadly puede hacerlo solo si dejas activada
> su opción de renovación automática. Con la cuenta de desarrollador de Apple (99 USD/año)
> dura un año.

## 4. Usarlo

1. Abre **PantallaExtra.exe** en la PC (puede quedarse abierto siempre).
2. Abre **PantallaExtra** en el iPad.
3. Conecta el cable USB‑C. En unos segundos aparece el escritorio extendido en el iPad.

La primera vez, Windows pide permiso de administrador (UAC) para registrar la resolución
exacta de tu iPad en el controlador: acepta. Solo pasa una vez.

Sin cable: deja ambos en la misma red Wi‑Fi y se conectan solos. Si no se encuentran, escribe
en la PC la IP que muestra el iPad y pulsa **Conectar**. Si conectas el cable mientras usas
Wi‑Fi, cambia solo a USB‑C.

**Consejos**

- En Windows, **Configuración → Sistema → Pantalla**: arrastra la pantalla del iPad al lado
  correcto de tu monitor y pon la **escala en 200 %** (el iPad tiene mucha resolución; sin
  escala todo se ve diminuto).
- **120 Hz**: actívalo en **Fluidez** si tu iPad es ProMotion y tu PC tiene tarjeta de video.
- Si va a tirones por Wi‑Fi, baja la **Calidad Wi‑Fi** o acerca el router.

### Gestos

| En el iPad | En Windows |
|---|---|
| Tocar | Clic |
| Mantener y arrastrar | Arrastrar (mover ventanas, seleccionar) |
| Deslizar con 2 dedos | Desplazar (rueda del ratón) |
| Tocar con 2 dedos | Clic derecho |
| Tocar con 3 dedos | Mostrar/ocultar estadísticas y opciones |
| Apple Pencil | Lápiz de Windows con presión e inclinación (sirve en apps de dibujo) |
| Pencil cerca de la pantalla (iPad Pro M2 o más nuevo) | Mueve el cursor sin hacer clic |
| Trackpad o ratón conectado al iPad | Cursor, clic, clic derecho y desplazamiento |

En las estadísticas puedes apagar **Dedos como ratón** (para usar solo el Pencil y apoyar la
mano) y **Desconectar**.

### Opciones del programa de Windows

| Opción | Para qué |
|---|---|
| Fluidez (60/120 Hz) | 120 Hz pide más a la tarjeta de video |
| Códec | "Automático" elige HEVC (mejor imagen) si tu tarjeta lo soporta; si no, H.264 |
| Calidad USB / Calidad Wi‑Fi (Mbps) | Más es más nítido; por Wi‑Fi, bájalo si hay tirones |
| Pantalla | "Nueva pantalla virtual" (lo normal) o mostrar en el iPad un monitor que ya tienes |
| Buscar el iPad por Wi‑Fi | Apágalo para usar solo el cable |

Los cambios se aplican en la siguiente conexión.

---

## Problemas comunes

| Problema | Qué hacer |
|---|---|
| El programa dice que falta el controlador | Instala Parsec VDD (paso 2.1) y reinicia la PC |
| No conecta por cable | Usa un cable que transmita datos; toca **Confiar** en el iPad; revisa que Dispositivos Apple o iTunes estén instalados; desconecta y vuelve a conectar |
| No conecta por Wi‑Fi | Misma red en ambos; en el iPad, **Ajustes → PantallaExtra → Red local** activado; en la PC, permite el programa en el Firewall; prueba escribiendo la IP del iPad |
| La pantalla se ve negra o congelada | Toca **Desconectar** en las estadísticas del iPad (3 dedos); se reconecta solo |
| El toque cae en otro lugar | Revisa que la escala de Windows no haya cambiado a mitad de la sesión; desconecta y reconecta |
| La app del iPad dejó de abrir | Pasaron 7 días: vuelve a firmarla con Sideloadly |
| Va lento | Usa el cable; en el programa, comprueba que el codificador sea de tu tarjeta de video (NVIDIA/AMD/Intel) y no "CPU". Si dice "captura GDI", es el modo de respaldo: actualiza el controlador de tu tarjeta de video |

El programa guarda un registro en `%APPDATA%\PantallaExtra\registro.txt` (botón **Ver
registro**). Para diagnóstico desde una terminal:

```
PantallaExtra.exe --consola              registro en la terminal
PantallaExtra.exe --consola --ip 192.168.1.20
PantallaExtra.exe --prueba --ip 192.168.1.20   patrón de prueba en vez del escritorio
```

---

## Cómo funciona (técnico)

- **Pantalla virtual**: el controlador Parsec VDD (IddCx) agrega un monitor a Windows con la
  resolución nativa del iPad (por ejemplo, 2732×2048 en el de 12,9").
- **Captura y compresión**: ffmpeg captura ese monitor con Desktop Duplication (`ddagrab`,
  sin pasar por el procesador) y lo comprime en la tarjeta de video (NVENC, AMF o Quick Sync)
  en HEVC o H.264, en modo de latencia ultra baja: sin fotogramas B, un fotograma por paquete.
- **Transporte**: TCP al puerto 52020 del iPad. Por cable pasa por usbmuxd (el servicio de
  Apple que ya usa iTunes), sin red de por medio. Por Wi‑Fi el iPad se anuncia con Bonjour.
- **iPad**: decodifica por hardware (VideoToolbox) y muestra cada fotograma en cuanto llega
  (AVSampleBufferDisplayLayer). Toques y Pencil vuelven a la PC y se inyectan con `SendInput`
  y el lápiz sintético de Windows (`InjectSyntheticPointerInput`).

```
ios/        App del iPad (Swift, UIKit). Proyecto generado con XcodeGen (project.yml)
windows/    Programa de Windows (Python). pantallaextra/ es el código
tools/      fake_ipad.py: iPad simulado para probar la PC sin iPad
.github/    Compilación automática (Mac para el .ipa, Windows para el .exe)
```

### Compilar

Todo se compila en GitHub Actions al subir cambios a `main` (`.github/workflows/compilar.yml`).
Para probar el programa de Windows desde el código:

```
cd windows
pip install -r requirements.txt
python -m pantallaextra                  (necesita ffmpeg en windows/ffmpeg/ o en el PATH)
python -m pantallaextra.selftest basico
```

Y para probar sin iPad, en dos terminales:

```
python tools/fake_ipad.py --segundos 10
cd windows && python -m pantallaextra --prueba --ip 127.0.0.1
```

## Licencias

- `PantallaExtra.exe` incluye **ffmpeg** (compilación GPL de
  [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds)), que se ejecuta como
  programa aparte. Su licencia va en `LICENCIA-ffmpeg.txt`; el código fuente está en
  [ffmpeg.org](https://ffmpeg.org).
- El controlador **Parsec VDD** es de Parsec y se descarga de su sitio; no se incluye aquí.
