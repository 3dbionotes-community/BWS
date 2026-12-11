import os

from django.core.management.base import BaseCommand, CommandError

from api.dataPaths import VALIDATION_TRACKS_DIR
from api.validation_tracks import (build_pdb_document, merge_vrs_maps, read_document, scan_emv_dir,
                                   scan_vrs_dir, write_json_atomic)


class Command(BaseCommand):
    """
    Per-residue validation tracks (viewer format), one JSON per PDB in --out.

    --source:     build the documents from the EMV .aa.pdb files (EMV is frozen: done once).
    --vrs-source: merge the VRS entries into the existing documents, so the maps pass from EMV
                  to VRS as VRS is populated. Only the PDBs with VRS data are rewritten.
    Both together: EMV first, then VRS.
    """

    help = "Build per-residue validation tracks from EMV .aa.pdb files and/or merge VRS entries"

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
        only = {pdb.lower() for pdb in options["pdb"]} if options["pdb"] else None
        os.makedirs(out, exist_ok=True)
        if source:
            self.build_emv(source, out, only)
        if vrs_source:
            self.merge_vrs(vrs_source, out, only)

    def build_emv(self, source, out, only):
        self.stdout.write("Scanning EMV %s ..." % source)
        found = scan_emv_dir(source)
        pdbs = sorted(only) if only else sorted(found)
        self.stdout.write("%d PDB entries with .aa.pdb files; building %d" % (len(found), len(pdbs)))

        built = empty = several_maps = failed = 0
        for number, pdb in enumerate(pdbs, start=1):
            if pdb not in found:
                self.stderr.write("%s: no .aa.pdb files" % pdb)
                empty += 1
                continue
            try:
                doc = build_pdb_document(pdb, found[pdb])
            except Exception as exc:
                self.stderr.write("%s: %s" % (pdb, exc))
                failed += 1
                continue
            if doc is None:
                empty += 1
                continue
            if len(doc["maps"]) > 1:
                several_maps += 1
            write_json_atomic(doc, os.path.join(out, "%s.json" % pdb))
            built += 1
            if number % 1000 == 0:
                self.stdout.write("  %d / %d" % (number, len(pdbs)))

        self.stdout.write(self.style.SUCCESS(
            "EMV: built %d, without data %d, failed %d, with several maps %d"
            % (built, empty, failed, several_maps)))

    def merge_vrs(self, vrs_source, out, only):
        self.stdout.write("Scanning VRS %s ..." % vrs_source)
        found = scan_vrs_dir(vrs_source)
        pdbs = sorted(pdb for pdb in found if only is None or pdb in only)
        self.stdout.write("%d PDB entries with VRS data; merging %d" % (len(found), len(pdbs)))

        merged = unchanged = failed = 0
        for pdb in pdbs:
            try:
                doc = merge_vrs_maps(read_document(out, pdb), pdb, found[pdb])
            except Exception as exc:
                self.stderr.write("%s: %s" % (pdb, exc))
                failed += 1
                continue
            if doc is None:
                unchanged += 1
                continue
            write_json_atomic(doc, os.path.join(out, "%s.json" % pdb))
            merged += 1

        self.stdout.write(self.style.SUCCESS(
            "VRS: merged %d PDB, without data %d, failed %d" % (merged, unchanged, failed)))
