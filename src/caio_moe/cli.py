import argparse
import json
import pathlib
import sys
from .core import corpus,evaluate,debate,aggregate,verdict,enforce_verdict,report,now,validate_refs,assess_context

def main():
    parser=argparse.ArgumentParser(description='Comité MOE CAIO: seis evaluadores, debate y dictamen')
    parser.add_argument('documents',type=pathlib.Path,help='Carpeta de documentos del proyecto')
    parser.add_argument('--output',type=pathlib.Path,default=pathlib.Path('results'))
    parser.add_argument('--config',type=pathlib.Path,default=pathlib.Path(__file__).resolve().parents[2]/'config/committee.json')
    parser.add_argument('--context',type=pathlib.Path,default=pathlib.Path(__file__).resolve().parents[2]/'context/CAIO-PROJECT-EVAL',help='Carpeta de referencias obligatorias')
    parser.add_argument('--context-max-chars',type=int,default=110000)
    parser.add_argument('--max-images',type=int,default=150,help='Máximo de imágenes/páginas procesadas con visión; falla si se excede')
    parser.add_argument('--max-chars',type=int,default=500000,help='Límite de caracteres de entrada (default 55000)')
    args=parser.parse_args()
    if args.max_chars<1000: parser.error('--max-chars debe ser >= 1000')
    config=json.loads(args.config.read_text(encoding='utf-8'))
    required=json.loads((args.context/'context_manifest.json').read_text(encoding='utf-8'))['required_files']
    missing=[f for f in required if not (args.context/f).is_file()]
    if missing: parser.error('Contextos faltantes: '+', '.join(missing))
    context_chunks,context_warnings,context_files=corpus(args.context,args.context_max_chars)
    if context_warnings: parser.error('Contexto incompleto: '+str(context_warnings))
    context_names={f['path'] for f in context_files}
    if not set(required).issubset(context_names): parser.error('Cobertura contextual incompleta')
    chunks,warnings,files=corpus(args.documents,args.max_chars,max_images=args.max_images)
    if warnings: parser.error('No se puede emitir veredicto con extracción documental incompleta: '+str(warnings))
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'evidencias.json').write_text(json.dumps(chunks,ensure_ascii=False,indent=2),encoding='utf-8')
    if warnings: print('ADVERTENCIAS:',*warnings,sep='\n - ',file=sys.stderr)
    # Control de comprensión por fuente: la evaluación no se inicia si falla.
    context_profile=assess_context(context_chunks,required)
    (args.output/'comprension_contexto.json').write_text(json.dumps(context_profile,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.output/'evidencias_contexto.json').write_text(json.dumps(context_chunks,ensure_ascii=False,indent=2),encoding='utf-8')
    reviews=evaluate(chunks,config,context_profile)
    # Checkpoints: si falla el debate o la consolidación se conservan las evaluaciones.
    (args.output/'evaluaciones.json').write_text(json.dumps(reviews,ensure_ascii=False,indent=2),encoding='utf-8')
    discussion=debate(reviews,chunks)
    (args.output/'debate.json').write_text(json.dumps(discussion,ensure_ascii=False,indent=2),encoding='utf-8')
    metrics=aggregate(reviews,config)
    decision=verdict(reviews,discussion,metrics,config,context_profile)
    decision=validate_refs(decision,{c['id'] for c in chunks})
    decision=enforce_verdict(decision,metrics,config)
    run={'fecha':now(),'config':config,'archivos':files,'advertencias':warnings,'metricas':metrics,'revisiones':reviews,'debate':discussion,'veredicto':decision,'comprension_contexto':context_profile,'archivos_contexto':context_files}
    (args.output/'veredicto.json').write_text(json.dumps(run,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.output/'informe.md').write_text(report(run),encoding='utf-8')
    print(f'VEREDICTO: {decision["veredicto"]} | PUNTAJE: {metrics["puntaje_sobre_100"]}')
    print('Informe:',args.output/'informe.md')

if __name__=='__main__':main()
