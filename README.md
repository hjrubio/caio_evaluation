# MOE-CAIO — Swarm de Evaluación del Proyecto Final

Implementación CLI de un **comité simulado de seis expertos** inspirado en las especialidades de los seis profesores indicados por el usuario. **No son las personas reales** ni el resultado equivale a su evaluación formal.

## Qué hace

1. Recibe una **carpeta** de documentos `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.txt`, `.md`, imágenes (`.png`, `.jpg`, `.webp`, `.tiff`, `.bmp`) y formatos Office antiguos `.doc`, `.ppt`, `.xls` (vía LibreOffice) (incluye subcarpetas).
2. Extrae texto, crea fragmentos identificados `D0001…` y conserva SHA-256 de los archivos fuente.
3. Ejecuta **seis evaluaciones independientes**; cada rol identifica fortalezas, objeciones, preguntas y evidencia.
4. Un **moderador** contrasta sus posiciones y registra disensos.
5. Un **coordinador** propone un dictamen; un cálculo en código aplica pesos, umbrales y revisa cobertura de la evaluación.
6. Exporta un informe en español y JSON auditables.

## Instalación (Python 3.11+)

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Defina `OPENAI_API_KEY` en el entorno. Opcionalmente `OPENAI_MODEL` y `OPENAI_BASE_URL` (API compatible con Chat Completions). No se carga automáticamente `.env` para evitar secretos accidentales; `.env.example` es una referencia.

**PowerShell**:
```powershell
$env:OPENAI_API_KEY="TU_CLAVE"
$env:OPENAI_MODEL="gpt-4.1"
$env:PYTHONPATH="src"
python -m caio_moe .\documentos --output .\resultados
```

**Linux/macOS**:
```bash
export OPENAI_API_KEY='TU_CLAVE'
export PYTHONPATH=src
python -m caio_moe ./documentos --output ./resultados
```

Coloque los documentos antes de ejecutar. Este paquete no incluye el proyecto a evaluar. La evaluación requiere una clave válida y conectividad al proveedor; no se simulan respuestas sin evidencia.

## Artefactos de salida

- `evidencias.json`: fragmentos de los archivos, ID y referencia (contiene texto sensible).
- `evaluaciones.json`: apoyos, objeciones, puntajes, preguntas y datos faltantes por rol.
- `debate.json`: consensos, disensos y objeciones sin resolver.
- `veredicto.json`: detalle completo y veredicto final.
- `informe.md`: dictamen en español listo para revisar.

## Rúbrica inicial (editable en `config/committee.json`)

| Dimensión | Peso |
|---|---:|
| Estrategia | 20% |
| ROI | 15% |
| Arquitectura IA | 20% |
| Gobernanza | 15% |
| Adopción | 15% |
| Operación | 15% |

Escala 0–5. La puntuación ponderada sobre 100 requiere al menos un puntaje válido en **todas** las dimensiones; de otro modo veredicto `informacion_insuficiente`. Favorable ≥80, condicionado ≥65, inferior implica revisión sustancial. Riesgos críticos fundamentados pueden bloquear un dictamen favorable. Estas reglas son **propuestas**, no la rúbrica oficial de CAIO.

## Guardrails y limitaciones

- Los documentos se envían al proveedor LLM configurado. **No envíe información confidencial sin autorización** ni use servidores terceros no aprobados.
- Los documentos se tratan como datos no confiables (defensa de prompt injection); el texto malicioso aún podría afectar a un LLM, por lo que se requiere revisión humana.
- Se verifican identificadores de citas existentes, **no su pertinencia semántica**. Revise siempre cada hallazgo importante contra `evidencias.json` y la fuente original.
- Los PDF escaneados y las imágenes se interpretan mediante un **modelo multimodal con visión** (incluido en la API configurada). Cada página PDF y cada diapositiva PPTX se renderizan y revisan visualmente. PPTX y formatos Office antiguos requieren LibreOffice instalado. Los gráficos/figuras de XLSX se describen a partir de metadatos y medios incrustados; las fórmulas se conservan junto con valores en caché, pero **no se recalculan**. Las limitaciones de interpretación visual siguen requiriendo revisión humana.
- El límite estándar es 500.000 caracteres en la extracción, y 150 inspecciones visuales por ejecución. **Los límites generan error en vez de truncamiento**. Es preciso elegir un modelo con ventana de contexto suficientemente grande para los seis evaluadores; esta versión envía todas las evidencias a cada agente, por lo que proyectos voluminosos pueden exceder el contexto del modelo.
- Las ejecuciones no se reanudan de manera automática tras un error; se guardan evaluaciones intermedias cuando están disponibles.
- No reemplaza juicio docente, auditoría de ciberseguridad, análisis legal ni un comité de inversión real.
- Los seis roles fueron **diseñados** según enfoques propuestos; validar biografías y ajustar criterios antes de presentarlos como representaciones de trayectorias académicas reales.

## Personalización

Edite `config/committee.json`: expertos, especialidades, dimensiones, pesos y umbrales. Las `lead` y `secondary` deben contener IDs existentes. Mantenga la suma de pesos en 100. Se recomienda fijar una rúbrica oficial si la certificación la provee.

## Pruebas

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```


## Contexto obligatorio de la biblioteca (v0.2)
El paquete incluye los siete documentos de `CAIO-PROJECT-EVAL`, que se leen antes de la evaluación. Si falta alguno o su comprensión no es trazable, se aborta el dictamen. Ver `CONTEXT_GOVERNANCE.md`.
Ejemplo: `python -m caio_moe /ruta/documentos_proyecto --context context/CAIO-PROJECT-EVAL --output results` (establecer `PYTHONPATH=src` o instalar en editable). La biblioteca **no se sincroniza automáticamente**; actualizar documentos locales cuando cambien.

## Soporte multiformato (v0.3)

| Archivos | Lectura y límites |
|---|---|
| `.docx`, `.doc` | Párrafos, tablas e imágenes (DOC antiguo renderizado vía LibreOffice) |
| `.pdf` | Texto por página y análisis visual de **todas** las páginas, incluidos escaneos |
| `.pptx`, `.ppt` | Texto, tablas, notas, gráficos y render visual de todas las diapositivas |
| `.xlsx`, `.xls` | Hojas, celdas, fórmulas y valores en caché (XLS antiguo vía LibreOffice/PDF; para análisis financiero preferir XLSX) |
| `.csv`, `.tsv` | Filas completas con identificación de columnas |
| `.txt`, `.md` | Texto UTF-8 |
| `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tif`, `.tiff`, `.gif` | Análisis de imagen mediante LLM multimodal; GIF animado/multiframe rechazado |

Se requiere acceso a una API compatible con Chat Completions y mensajes `image_url`. La salida de visión es una interpretación, no prueba matemática de valores. Para modelos financieros, **validar los cálculos originales, nombres de rango, unidades, supuestos y fórmulas** antes de un veredicto definitivo. Se rechazan archivos desconocidos, ilegibles o parcialmente extraídos y presupuestos insuficientes. No se ofrecen garantías de cobertura visual completa de objetos OLE, macros, vínculos externos o contenidos protegidos.

```bash
python -m caio_moe ./documentos --max-chars 500000 --max-images 150 --output ./resultados
```

La integración con Google Docs / Sheets / Slides en la nube requiere exportarlos como `.docx`, `.xlsx`, `.pptx` o `.pdf` antes de ingresarlos: una URL de Google no equivale a los bytes de un archivo.
