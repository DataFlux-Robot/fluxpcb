import Fluxpcb.Board
import Std.Data.HashMap
import Std.Data.HashSet

namespace Fluxpcb

/-- Everything outside `touched` must be identical between the two states. -/
def sameOutside (before after : State) (touched : Array String) : Bool :=
  let touchedSet : Std.HashSet String :=
    touched.foldl (fun acc t => acc.insert t) (∅ : Std.HashSet String)
  let afterMap : Std.HashMap String Item :=
    after.items.foldl (fun acc i => acc.insert i.id i) (∅ : Std.HashMap String Item)
  let beforeMap : Std.HashMap String Item :=
    before.items.foldl (fun acc i => acc.insert i.id i) (∅ : Std.HashMap String Item)
  before.items.all (fun i =>
    touchedSet.contains i.id ||
    match afterMap.get? i.id with
    | some j => i == j
    | none => false) &&
  after.items.all (fun j =>
    touchedSet.contains j.id ||
    (beforeMap.get? j.id).isSome)

/-- A reused proof is only valid if its scope was not touched. -/
def scopeDisjoint (scope touched : Array String) : Bool :=
  let touchedSet : Std.HashSet String :=
    touched.foldl (fun acc t => acc.insert t) (∅ : Std.HashSet String)
  scope.all (fun x => !touchedSet.contains x)

/-- Rules, layers and the ref→pad map are not items: a change in any of them
    changes what every claim means, so no proof can be carried across it. -/
def contextSame (before after : State) : Bool :=
  before.rules == after.rules &&
  before.layers == after.layers &&
  before.footprints == after.footprints

def frameOk (before after : State) (touched : Array String)
    (carried : Array (String × Array String)) : Bool :=
  sameOutside before after touched &&
  contextSame before after &&
  carried.all (fun (_, scope) => scopeDisjoint scope touched)

end Fluxpcb
