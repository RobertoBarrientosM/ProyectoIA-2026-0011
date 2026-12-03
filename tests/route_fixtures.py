"""Synthetic route cases for repeatable v0.8.1/v0.8.2 comparison."""
from dataclasses import dataclass

import pymupdf


@dataclass(frozen=True)
class Case:
    key: str
    origin: str | None
    dest: str | None
    expected_origin: str | None
    expected_dest: str | None
    kind: str
    extras: tuple = ()
    notes: tuple = ()


A = "Patio Álvarez"
C = "Patio Cardonal"
L = "Patio Lavoz"
E1 = "Centro Isla Aurora 1"
E2 = "Centro Isla Aurora 2"
T1 = "Centro Isla Robleda 1"
T2 = "Centro Isla Robleda 2"
PROVIDER = "Proveedor Sintético"
UNKNOWN = "Indeterminado"


CASES = (
    Case("entrada_cardonal",E1,C,E1,C,"Entrada"),
    Case("entrada_alvarez",E1,"Bodega Aysén",E1,A,"Entrada"),
    Case("entrada_lavoz",E1,L,E1,L,"Entrada"),
    Case("salida_centro",C,E1,C,E1,"Salida",("Señor(es): Operador Logístico SpA",)),
    Case("salida_proveedor",A,PROVIDER,A,PROVIDER,"Salida"),
    Case("traslado_corto","Cardonal","Lavoz",C,L,"Traslado"),
    Case("centro_gestor",E1,PROVIDER,E1,PROVIDER,"Directo externo"),
    Case("desde_explicito",None,None,E1,A,"Entrada",(),("Observaciones: Desde Centro Isla Aurora 1 hacia Patio Álvarez",)),
    Case("retiro_explicito",None,None,C,T1,"Salida",(),("Observaciones: Retiro desde Cardonal hacia Centro Isla Robleda 1",)),
    Case("traslado_explicito",None,None,A,L,"Traslado",(),("Observaciones: Traslado de materiales desde Patio Álvarez a Lavoz",)),
    Case("origen_duplicado",E1,C,None,C,UNKNOWN,("Origen: Centro Isla Aurora 2",)),
    Case("contradiccion_obs",E1,C,E1,None,UNKNOWN,(),("Observaciones: Desde Centro Isla Aurora 1 hacia Patio Lavoz",)),
    Case("centro_ilegible","Centro Isla Au?ora 2",C,None,C,UNKNOWN),
    Case("centro_numero_unido","Centr0 Isla Aurora2",C,E2,C,"Entrada"),
    Case("familia_numerada","Centro Isla Robleda",C,None,C,UNKNOWN),
    Case("lugar_emision",None,A,None,A,UNKNOWN,("Pto. de Emisión: Centro Isla Aurora 1",)),
    Case("centro_centro",E1,T2,E1,T2,"Sin patio documental"),
    Case("base_melinka","Base Melinka",L,None,L,UNKNOWN),
    Case("contradiccion_fisica",E1,C,E1,None,UNKNOWN,("Punto de Destino: Patio Lavoz",)),
    Case("solicitud_no_realizada",None,None,None,None,UNKNOWN,(),("Observaciones: Se solicita retiro desde Cardonal hacia Centro Isla Robleda 1",)),
    Case("pto_destino_externo",E2,None,E2,PROVIDER,"Directo externo",("Punto de Destino: Proveedor Sintético",)),
)


def dispatch(cases):
    with pymupdf.open() as doc:
        for index, case in enumerate(cases):
            page = doc.new_page(width=660,height=682)
            def draw(x,y,text):
                page.insert_text((x,y),text,fontsize=10)
            for x,y,text in [(355,27,"R.U.T.: 00.000.003-5"),(355,46,f"N {998201+index}"),
                             (355,72,"Fecha: 26/11/2026")]:
                draw(x,y,text)
            if case.origin:
                draw(25,100,"Origen: "+case.origin)
            if case.dest:
                draw(25,126,"Destino: "+case.dest)
            for i,text in enumerate(case.extras):
                draw(278 if text.startswith("Origen:") else 25,149+i*22,text)
            for x,title in [(25,"CODIGO"),(90,"PRODUCTO"),(267,"UNIDAD"),(345,"CANTIDAD"),(490,"PRECIO")]:
                draw(x,214,title)
            for x,text in [(25,"7100"),(90,"Boyas"),(267,"UN"),(365,"3"),(500,"0")]:
                draw(x,246,text)
            draw(25,285,"TOTAL")
            for i,text in enumerate(case.notes):
                draw(25,413+19*i,text)
        return doc.tobytes()
