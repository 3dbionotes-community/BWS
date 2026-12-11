import os

from django.core.management.base import BaseCommand, CommandError

from api.dataPaths import VALIDATION_TRACKS_DIR
from api.validation_tracks import build_pdb_document, merge_sources, scan_emv_dir, scan_vrs_dir, write_json_atomic


class Command(BaseCommand):
    """
    Build per-residue validation tracks (viewer format) from EMV .aa.pdb files and VRS JSON.
    One JSON per PDB in --out. A map with VRS data takes all its tracks from VRS.
    Pass both sources together: a PDB document is rewritten with the maps found in this run.
    """

    help = "Build per-residue validation tracks from EMV .aa.pdb files and VRS JSON"

    def add_arguments(self, parser):
        parser.add_argument("--source",
                            help="EMV: folder with one subfolder per EMDB map (emd-xxxxx) containing <pdb>.<algorithm>.aa.pdb")
        parser.add_argument("--vrs-source",
                            help="VRS: folder with one subfolder per EMDB entry (EMD-xxxxx) containing the summary and per-residue JSON")
        parser.add_argument("--out", default=VALIDATION_TRACKS_DIR,
                            help="Output folder (default: %(default)s)")
        parser.add_argument("--pdb", action="append",
                            help="Only this PDB (can be repeated)")

    def handle(self, *args, **options):
        source, vrs_source, out = options["source"], options["vrs_source"], options["out"]
        if not source and not vrs_source:
            raise CommandError("Give --source (EMV), --vrs-source (VRS) or both")
        os.makedirs(out, exist_ok=True)

        found_emv = found_vrs = {}
        if source:
            self.stdout.write("Scanning EMV %s ..." % source)
            found_emv = scan_emv_dir(source)
        if vrs_source:
            self.stdout.write("Scanning VRS %s ..." % vrs_source)
            found_vrs = scan_vrs_dir(vrs_source)
        found, sources = merge_sources(found_emv, found_vrs)

        pdbs = [pdb.lower() for pdb in options["pdb"]] if options["pdb"] else sorted(found)
        self.stdout.write("%d PDB entries (EMV %d, VRS %d); building %d"
                          % (len(found), len(found_emv), len(found_vrs), len(pdbs)))

        built = empty = several_maps = failed = from_vrs = 0
        for number, pdb in enumerate(pdbs, start=1):
            if pdb not in found:
                self.stderr.write("%s: no validation files" % pdb)
                empty += 1
                continue
            try:
                doc = build_pdb_document(pdb, found[pdb], sources[pdb])
            except Exception as exc:
                self.stderr.write("%s: %s" % (pdb, exc))
                failed += 1
                continue
            if doc is None:
                empty += 1
                continue
            if len(doc["maps"]) > 1:
                several_maps += 1
            if "VRS" in doc["sources"].values():
                from_vrs += 1
            write_json_atomic(doc, os.path.join(out, "%s.json" % pdb))
            built += 1
            if number % 1000 == 0:
                self.stdout.write("  %d / %d" % (number, len(pdbs)))

        self.stdout.write(self.style.SUCCESS(
            "Built %d (with VRS maps %d), without data %d, failed %d, with several maps %d"
            % (built, from_vrs, empty, failed, several_maps)))
