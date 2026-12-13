import Lean.Data.Json
open Lean

namespace Fluxpcb

/-! The canonical board state the kernel reasons about.

    Coordinates are integer nanometres (KiCad's own unit), shapes are the
    three primitives the extractor emits (segment/circle/polygon), and every
    claim/certificate refers to items by id.  `canonical` + `fnv1a` are the
    drift check: the Python extractor builds the same string; any field the
    parser drops changes the digest. -/

inductive Shape where
  | seg (x1 y1 x2 y2 w : Int)
  | circle (cx cy r : Int)
  | poly (pts : Array (Int × Int))
deriving Repr, Inhabited, BEq

structure Item where
  id : String
  net : String
  layers : List String
  shape : Shape
  /-- Drill diameter in nm (-1 = no hole).  Vias and PTH pads carry one. -/
  drill : Int := -1
  /-- Second drill axis for a slot (-1 = round hole). -/
  drillY : Int := -1
  /-- Via span as "Top-Bottom" layer names ("" for pads/tracks). -/
  span : String := ""
  /-- A non-plated hole: it is a hole, not copper. -/
  npth : Bool := false
  /-- Copper graphics (logos, drawing shapes): copper, but not a track. -/
  graphic : Bool := false
  /-- Extracted filled copper zone polygon (GND/PWR planes). -/
  zone : Bool := false
  /-- Cutout holes (antipads / thermal reliefs) inside a poly item, nm. -/
  holes : Array (Array (Int × Int)) := #[]
deriving Repr, Inhabited, BEq

structure State where
  schema : String
  board : String
  layers : List String
  items : Array Item
  rules : List (String × Int)
  netPads : List (String × Array String)
  /-- ref -> pad ids.  Not needed for connectivity, but footprint identity is
      what module contracts split on, so it must be inside the digest and the
      frame: renaming a ref changes the boundary without moving any copper. -/
  footprints : List (String × Array String)
  /-- Copper zone count.  When `zonesExtracted` is false and `zones > 0`,
      zone copper was not extracted and clearance/edge cannot be claimed. -/
  zones : Int := 0
  /-- True iff all copper zones on the board were filled and extracted into `items`. -/
  zonesExtracted : Bool := false
  /-- Board outline polygon (Edge.Cuts), nm. -/
  outline : Array (Int × Int) := #[]
  digest : String
deriving Inhabited

def jInt (j : Json) (k : String) : Except String Int := do
  let v ← j.getObjVal? k
  Json.getInt? v

def jStr (j : Json) (k : String) : Except String String := do
  let v ← j.getObjVal? k
  Json.getStr? v

def jArr (j : Json) (k : String) : Except String (Array Json) := do
  let v ← j.getObjVal? k
  Json.getArr? v

def strList (j : Json) : Except String (List String) := do
  let a ← Json.getArr? j
  a.toList.mapM Json.getStr?

def shapeOf (j : Json) : Except String Shape := do
  let k ← jStr j "kind"
  match k with
  | "seg" => do
      let x1 ← jInt j "x1"; let y1 ← jInt j "y1"
      let x2 ← jInt j "x2"; let y2 ← jInt j "y2"
      let w ← jInt j "w"
      pure (.seg x1 y1 x2 y2 w)
  | "circle" => do
      let cx ← jInt j "cx"; let cy ← jInt j "cy"; let r ← jInt j "r"
      pure (.circle cx cy r)
  | "poly" => do
      let ps ← jArr j "pts"
      let pts ← ps.mapM (fun p => do
        let a ← Json.getArr? p
        if a.size != 2 then throw "poly point needs 2 numbers"
        let x ← Json.getInt? (a[0]!)
        let y ← Json.getInt? (a[1]!)
        pure (x, y))
      pure (.poly pts)
  | other => throw s!"unsupported shape: {other}"

def ptsOf (j : Json) : Except String (Array (Int × Int)) := do
  let ps ← Json.getArr? j
  ps.mapM (fun p => do
    let a ← Json.getArr? p
    if a.size != 2 then throw "poly point needs 2 numbers"
    let x ← Json.getInt? (a[0]!)
    let y ← Json.getInt? (a[1]!)
    pure (x, y))

def itemOf (j : Json) : Except String Item := do
  let id ← jStr j "id"
  let net ← jStr j "net"
  let layers ← (j.getObjVal? "layers") >>= strList
  let sh ← (j.getObjVal? "shape") >>= shapeOf
  let drill ← match j.getObjVal? "drill" with
    | .ok v => pure ((Json.getInt? v).toOption.getD (-1))
    | .error _ => pure (-1)
  let span ← match j.getObjVal? "span" with
    | .ok v => pure ((Json.getStr? v).toOption.getD "")
    | .error _ => pure ""
  let drillY ← match j.getObjVal? "drill_y" with
    | .ok v => pure ((Json.getInt? v).toOption.getD (-1))
    | .error _ => pure (-1)
  let npth ← match j.getObjVal? "npth" with
    | .ok v => pure ((Json.getBool? v).toOption.getD false)
    | .error _ => pure false
  let graphic ← match j.getObjVal? "graphic" with
    | .ok v => pure ((Json.getBool? v).toOption.getD false)
    | .error _ => pure false
  let zone ← match j.getObjVal? "zone" with
    | .ok v => pure ((Json.getBool? v).toOption.getD false)
    | .error _ => pure false
  let holes ← match j.getObjVal? "holes" with
    | .ok v => do
        let ha ← Json.getArr? v
        ha.mapM ptsOf
    | .error _ => pure #[]
  pure { id := id, net := net, layers := layers, shape := sh,
         drill := drill, drillY := drillY, span := span, npth := npth,
         graphic := graphic, zone := zone, holes := holes }

def jsonInt (v : Json) : Int :=
  (Json.getInt? v).toOption.getD 0

def rulesOf (j : Json) : Except String (List (String × Int)) := do
  let o ← j.getObj?
  pure (o.toList.map (fun (k, v) => (k, jsonInt v)))

def netPadsOf (j : Json) : Except String (List (String × Array String)) := do
  let o ← j.getObj?
  o.toList.mapM (fun (k, v) => do
    let a ← Json.getArr? v
    let ids ← a.mapM Json.getStr?
    pure (k, ids))

def stateOf (j : Json) : Except String State := do
  let schema ← jStr j "schema"
  let board ← jStr j "board"
  let layers ← (j.getObjVal? "layers") >>= strList
  let itemsJ ← jArr j "items"
  let items ← itemsJ.mapM itemOf
  let rulesJ ← j.getObjVal? "rules"
  let rules ← rulesOf rulesJ
  let netsJ ← j.getObjVal? "netPads"
  let netPads ← netPadsOf netsJ
  let fps ← match j.getObjVal? "footprints" with
    | .ok v => netPadsOf v
    | .error _ => pure []
  let zones ← match j.getObjVal? "zones" with
    | .ok v => pure ((Json.getInt? v).toOption.getD 0)
    | .error _ => pure 0
  let zonesExtracted ← match j.getObjVal? "zones_extracted" with
    | .ok v => pure ((Json.getBool? v).toOption.getD false)
    | .error _ => pure false
  let outline ← match j.getObjVal? "outline" with
    | .ok v => do
        let a ← Json.getArr? v
        a.mapM (fun p => do
          let q ← Json.getArr? p
          if q.size != 2 then throw "outline point needs 2 numbers"
          let x ← Json.getInt? (q[0]!)
          let y ← Json.getInt? (q[1]!)
          pure (x, y))
    | .error _ => pure #[]
  let digest ← jStr j "digest"
  pure { schema, board, layers, items, rules, netPads, footprints := fps,
         zones := zones, zonesExtracted := zonesExtracted, outline := outline, digest }

def ptsStr (pts : Array (Int × Int)) : String :=
  String.intercalate ";" (pts.toList.map (fun (x, y) => s!"{x},{y}"))

def shapeStr : Shape → String
  | .seg x1 y1 x2 y2 w => s!"seg:{x1},{y1},{x2},{y2},{w}"
  | .circle cx cy r => s!"cir:{cx},{cy},{r}"
  | .poly pts => "poly:" ++ ptsStr pts

def canonicalLines (s : State) : Array String :=
  let items := s.items.qsort (fun a b => a.id < b.id)
  let rules := s.rules.toArray.qsort (fun a b => a.1 < b.1)
  let nets := s.netPads.toArray.qsort (fun a b => a.1 < b.1)
  let fps := s.footprints.toArray.qsort (fun a b => a.1 < b.1)
  let acc : Array String := #["v2", s.schema, s.board, String.intercalate "," s.layers]
  let acc := items.foldl (fun a i =>
    let line :=
      s!"i|{i.id}|{i.net}|{String.intercalate "," i.layers}|{shapeStr i.shape}" ++
      (if i.drill >= 0 then
        s!"|d={i.drill}" ++ (if i.drillY >= 0 then s!",{i.drillY}" else "")
       else "") ++
      (if i.span != "" then s!"|s={i.span}" else "") ++
      (if i.npth then "|npth" else "") ++
      (if i.graphic then "|gr" else "") ++
      (if i.zone then "|zn" else "") ++
      (if !i.holes.isEmpty then
        "|h=" ++ String.intercalate "/" (i.holes.toList.map ptsStr)
       else "")
    a.push line) acc
  let acc := rules.foldl (fun a (k, v) => a.push s!"r|{k}={v}") acc
  let acc := nets.foldl (fun a (n, ids) => a.push s!"n|{n}:{String.intercalate "," ids.toList}") acc
  let acc := fps.foldl (fun a (n, ids) => a.push s!"f|{n}:{String.intercalate "," ids.toList}") acc
  let acc := acc.push (s!"z|{s.zones}" ++ (if s.zonesExtracted then "|ex" else ""))
  if s.outline.isEmpty then acc else acc.push ("o|" ++ ptsStr s.outline)

def canonical (s : State) : String :=
  String.intercalate "\n" (canonicalLines s).toList

@[inline] def fnv1aStep (h : UInt64) (byte : UInt8) : UInt64 :=
  (h ^^^ byte.toUInt64) * 1099511628211

def fnv1aStr (h0 : UInt64) (s : String) : UInt64 :=
  let b := s.toUTF8
  let n := b.size
  let rec go (i : Nat) (h : UInt64) : UInt64 :=
    if i >= n then h
    else go (i + 1) (fnv1aStep h (b.get! i))
  go 0 h0

def fnv1a (s : String) : UInt64 :=
  fnv1aStr 14695981039346656037 s

def fnv1aLines (lines : Array String) : UInt64 :=
  let n := lines.size
  let rec go (i : Nat) (h : UInt64) : UInt64 :=
    if i >= n then h
    else
      let h1 := if i == 0 then h else fnv1aStep h 10
      go (i + 1) (fnv1aStr h1 lines[i]!)
  go 0 14695981039346656037

def digestOf (s : State) : String := toString (fnv1aLines (canonicalLines s))

end Fluxpcb
