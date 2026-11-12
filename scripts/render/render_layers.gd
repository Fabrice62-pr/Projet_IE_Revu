extends RefCounted
## Couches de rendu (VisualInstance3D.layers / Camera3D.cull_mask) utilisées par les caméras
## embarquées des drones (scripts/drones/drone_cameras.gd) :
##
##   couche 1        (bit 0)      : le monde (par défaut)
##   couches 2 à 10  (bits 1..9)  : carcasse de chaque drone (un drone ne voit pas la sienne)
##   couche 17       (bit 16)     : personnages (remplacés par leur silhouette chaude en thermique)
##   couche 18       (bit 17)     : fumée (la caméra thermique voit au travers)
##   couche 19       (bit 18)     : aides d'affichage (étiquettes, faisceaux) : jamais filmées
##   couche 20       (bit 19)     : signatures thermiques (vues SEULEMENT par la caméra thermique)
##
## La caméra libre (écran principal) voit tout sauf les signatures thermiques.

const ALL := (1 << 20) - 1
const DRONE_FIRST_BIT := 1
const DRONE_SLOTS := 9
const PEOPLE := 1 << 16
const SMOKE := 1 << 17
const AIDS := 1 << 18
const THERMAL := 1 << 19
const MAIN_CAMERA := ALL & ~THERMAL


static func drone_bit(index: int) -> int:
	return 1 << (DRONE_FIRST_BIT + index % DRONE_SLOTS)


## Masque d'une caméra embarquée : tout le monde réel sauf sa propre carcasse et les aides ;
## en thermique, les silhouettes chaudes remplacent les personnages et la fumée disparaît.
static func drone_camera_mask(index: int, thermal: bool) -> int:
	var m := ALL & ~AIDS & ~drone_bit(index)
	if thermal:
		m &= ~PEOPLE & ~SMOKE
	else:
		m &= ~THERMAL
	return m


## Place tous les VisualInstance3D sous `node` (lui compris) sur les couches `mask`,
## sauf les étiquettes (Label3D), toujours sur la couche des aides.
static func set_layers(node: Node, mask: int) -> void:
	if node is Label3D:
		(node as Label3D).layers = AIDS
	elif node is VisualInstance3D:
		(node as VisualInstance3D).layers = mask
	for c in node.get_children():
		set_layers(c, mask)
