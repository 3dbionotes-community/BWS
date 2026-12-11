from django.test import TestCase
import os
import tempfile
import time
import json
from django.test import SimpleTestCase

from .localres_table import get_table, read_table
from .validation_tracks import (build_pdb_document, get_chain_tracks, merge_sources, read_vrs_values,
                                scan_emv_dir, scan_vrs_dir, write_json_atomic, HIDDEN_ALGORITHMS)

# Create your tests here.

TABLE = (
    "emd-0001\t2.0\t1.5\t2.5\n"
    "emd-0002\t3.0\t2.5\t3.5\n"
    "emd-0003\t4.0\t3.5\t4.5\n"
    "emd-0002\t3.2\t2.7\t3.7\n"  
    "emd-0004\tbad\t1\t2\n"     
    "emd-0005\t-1\t-1\t-1\n"     
    "\n"
)


class LocalResTableTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        self.tmp.write(TABLE)
        self.tmp.close()

    def tearDown(self):
        os.unlink(self.tmp.name)

    def test_rows_duplicates_and_invalid(self):
        table = read_table(self.tmp.name)
        self.assertEqual(sorted(table.rows), ["emd-0001", "emd-0002", "emd-0003"])
        self.assertEqual(table.duplicates, 1)
        self.assertEqual(table.skipped, 2)

    def test_last_row_wins(self):
        row = read_table(self.tmp.name).get("EMD-0002")
        self.assertEqual((row.median, row.quartile25, row.quartile75), (3.2, 2.7, 3.7))

    def test_missing_entry(self):
        self.assertIsNone(read_table(self.tmp.name).get("emd-9999"))

    def test_rank_same_definition_as_before(self):
        table = read_table(self.tmp.name)
        self.assertEqual(table.rank(2.0), 33)
        self.assertEqual(table.rank(3.2), 66)
        self.assertEqual(table.rank(4.0), 100)
        self.assertEqual(table.rank(1.0), 0)

    def test_cache_reloads_when_file_changes(self):
        first = get_table(self.tmp.name)
        self.assertIs(get_table(self.tmp.name), first)
        with open(self.tmp.name, "a") as f:
            f.write("emd-0006\t5.0\t4.5\t5.5\n")
        future = time.time() + 10
        os.utime(self.tmp.name, (future, future))
        self.assertIn("emd-0006", get_table(self.tmp.name).rows)


def _atom(serial, name, residue, chain, number, value):
    """One ATOM line with the value in columns 55-60 (as in EMV .aa.pdb files)."""
    return "ATOM  %5d %-4s %3s %1s%4d    %8.3f%8.3f%8.3f%6.2f%6.2f           C\n" % (
        serial, " " + name if len(name) < 4 else name, residue, chain, number, 0, 0, 0, value, 0)


class ValidationTracksTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "src")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        self._write("emd-11328/6zow.deepres.aa.pdb", [
            ("N", "ALA", "A", 27, 9.9), ("CA", "ALA", "A", 27, 3.95), ("CB", "ALA", "A", 27, 8.8),
            ("CA", "GLY", "A", 28, 1.2),   # below the 1.5 threshold: not used for minVal
            ("CA", "SER", "B", 1, 4.5),
            ("N", "CAS", "B", 2, 9.0),     # residue name contains "CA": not a CA atom
            ("CA", "CAS", "B", 2, 5.0),
        ])
        self._write("emd-11328/6zow.mapq.aa.pdb", [("CA", "ALA", "A", 27, 0.7)])
        self._write("emd-11328/6zow.fscqR.aa.pdb", [("CA", "ALA", "A", 27, 0.1)])  # ignored variant
        self._write("emd-27146/8d2q.fscq.aa.pdb", [("CA", "ALA", "A", 1, 0.1)])
        self._write("emd-29511/8d2q.fscq.aa.pdb", [("CA", "ALA", "A", 1, 0.2)])
        self._write("emd-29511/8d2q.daq.aa.pdb", [("CA", "ALA", "A", 1, 0.3), ("CA", "ALA", "C", 1, 0.4)])
        for pdb, maps in scan_emv_dir(self.src).items():
            write_json_atomic(build_pdb_document(pdb, maps), os.path.join(self.out, pdb + ".json"))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, relpath, rows):
        path = os.path.join(self.src, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("".join(_atom(i, *row) for i, row in enumerate(rows, start=1)))

    def test_scan(self):
        found = scan_emv_dir(self.src)
        self.assertEqual(sorted(found["6zow"]["emd-11328"]), ["deepres", "mapq"])
        self.assertEqual(sorted(found["8d2q"]), ["emd-27146", "emd-29511"])

    def test_only_ca_atoms_in_viewer_format_and_order(self):
        tracks = get_chain_tracks(self.out, "6ZOW", "A")
        self.assertEqual([t["algorithm"] for t in tracks], ["deepres", "mapq"])
        deepres = tracks[0]
        self.assertEqual(list(deepres), ["chain", "data", "minVal", "maxVal", "algorithm", "algoType"])
        self.assertEqual(deepres["data"], [{"begin": "27", "value": 3.95}, {"begin": "28", "value": 1.2}])
        self.assertEqual((deepres["minVal"], deepres["maxVal"]), (3.95, 3.95))
        chain_b = get_chain_tracks(self.out, "6zow", "B")[0]["data"]
        self.assertEqual(chain_b, [{"begin": "1", "value": 4.5}, {"begin": "2", "value": 5.0}])

    def test_default_map_has_most_algorithms(self):
        with open(os.path.join(self.out, "8d2q.json")) as f:
            doc = json.load(f)
        self.assertEqual(doc["default_emdb"], "emd-29511")
        self.assertEqual(sorted(doc["maps"]), ["emd-27146", "emd-29511"])

    def test_missing(self):
        self.assertIsNone(get_chain_tracks(self.out, "6zow", "Z"))
        self.assertIsNone(get_chain_tracks(self.out, "1abc", "A"))

    def test_hidden_algorithms_kept_in_file_but_not_served(self):
        self.assertIn("daq", HIDDEN_ALGORITHMS)
        with open(os.path.join(self.out, "8d2q.json")) as f:
            doc = json.load(f)
        in_file = [t["algorithm"] for t in doc["maps"]["emd-29511"]["A"]]
        self.assertEqual(in_file, ["fscq", "daq"])
        served = get_chain_tracks(self.out, "8d2q", "A")
        self.assertEqual([t["algorithm"] for t in served], ["fscq"])
        self.assertIsNone(get_chain_tracks(self.out, "8d2q", "C"))  # only DAQ: nothing to serve


def _vrs_json(chains):
    """VRS per-residue JSON: {chain: [(residue number, value)]}."""
    return {"resource": "test (VRS)", "entry": {}, "chains": [
        {"name": name, "seqData": [{"resSeqName": "ALA", "resSeqNumber": n, "scoreValue": v} for n, v in residues]}
        for name, residues in chains.items()]}


class VrsTracksTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.emv = os.path.join(self.tmp.name, "emv")
        self.vrs = os.path.join(self.tmp.name, "vrs")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.out)
        # EMV: 7ap8 with two maps; emd-11850 will be replaced by VRS, emd-11851 stays EMV
        self._emv("emd-11850/7ap8.deepres.aa.pdb", [("CA", "ALA", "A", 2, 9.0)])
        self._emv("emd-11850/7ap8.monores.aa.pdb", [("CA", "ALA", "A", 2, 9.0)])
        self._emv("emd-11851/7ap8.deepres.aa.pdb", [("CA", "ALA", "A", 2, 5.0)])
        # VRS: emd-11850 / 7ap8 with DeepRes and MapQ (EMV-style names), one listed file missing
        self._vrs("EMD-11850", "XmippProtDeepRes_EMD-11850_7ap8.json", {"A": [(2, 3.8), (1269, 3.23)], "N": [(45, 4.99)]})
        self._vrs("EMD-11850", "emd_11850_pdb_7ap8_emv_mapq.json", {"A": [(2, 0.53)]})
        self._json("EMD-11850/EMD-11850_7ap8_bws_summary.json", {
            "emdb": "EMD-11850", "pdb": "7ap8",
            "tracks": {"deepRes": "XmippProtDeepRes_EMD-11850_7ap8.json",
                       "MapQ": "emd_11850_pdb_7ap8_emv_mapq.json",
                       "FSCQ": "XmippProtValFit_EMD-11850_7ap8.json"}})  # not copied
        maps, sources = merge_sources(scan_emv_dir(self.emv), scan_vrs_dir(self.vrs))
        for pdb in maps:
            write_json_atomic(build_pdb_document(pdb, maps[pdb], sources[pdb]), os.path.join(self.out, pdb + ".json"))

    def tearDown(self):
        self.tmp.cleanup()

    def _emv(self, relpath, rows):
        path = os.path.join(self.emv, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("".join(_atom(i, *row) for i, row in enumerate(rows, start=1)))

    def _json(self, relpath, doc):
        path = os.path.join(self.vrs, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f)

    def _vrs(self, entry, fname, chains):
        self._json(os.path.join(entry, fname), _vrs_json(chains))

    def _doc(self, pdb):
        with open(os.path.join(self.out, pdb + ".json")) as f:
            return json.load(f)

    def test_read_vrs_values(self):
        path = os.path.join(self.tmp.name, "old_style.json")
        with open(path, "w") as f:
            json.dump({"chains": [{"name": "A ", "seqData": [  # old EMV style: padded chain and text values
                {"resSeqName": "ALA", "resSeqNumber": "  2", "scoreValue": "  0.77"},
                {"resSeqName": "SER", "resSeqNumber": 3, "scoreValue": None}]}]}, f)  # skipped
        self.assertEqual(read_vrs_values(path), {"A": [("2", 0.77)]})

    def test_scan_uses_summary_and_skips_missing_files(self):
        found = scan_vrs_dir(self.vrs)
        self.assertEqual(sorted(found["7ap8"]["emd-11850"]), ["deepres", "mapq"])

    def test_vrs_replaces_the_whole_map(self):
        doc = self._doc("7ap8")
        self.assertEqual(doc["sources"], {"emd-11850": "VRS", "emd-11851": "EMV"})
        algorithms = [t["algorithm"] for t in doc["maps"]["emd-11850"]["A"]]
        self.assertEqual(algorithms, ["deepres", "mapq"])  # EMV monores is not mixed in

    def test_vrs_values_in_viewer_format(self):
        doc = self._doc("7ap8")
        deepres = doc["maps"]["emd-11850"]["A"][0]
        self.assertEqual(deepres["data"], [{"begin": "2", "value": 3.8}, {"begin": "1269", "value": 3.23}])
        self.assertEqual(doc["maps"]["emd-11850"]["N"][0]["data"], [{"begin": "45", "value": 4.99}])

    def test_default_map_and_source(self):
        doc = self._doc("7ap8")
        self.assertEqual(doc["default_emdb"], "emd-11850")  # two algorithms against one
        self.assertEqual(doc["source"], "VRS")
        served = get_chain_tracks(self.out, "7ap8", "A")
        self.assertEqual([t["algorithm"] for t in served], ["deepres", "mapq"])
