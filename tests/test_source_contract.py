"""Frozen independently extracted notebook AST contracts, not self-generated expectations."""
import ast
import hashlib
import json
from pathlib import Path

class Normalize(ast.NodeTransformer):
    def visit_Attribute(self,node):
        self.generic_visit(node)
        if isinstance(node.value,ast.Name) and node.value.id.startswith('_m_'):
            return ast.copy_location(ast.Name(id=node.attr,ctx=node.ctx),node)
        return node
    def visit_FunctionDef(self,node):
        self.generic_visit(node)
        if node.body and isinstance(node.body[0],ast.Expr) and isinstance(node.body[0].value,ast.Constant) and isinstance(node.body[0].value.value,str):
            node.body=node.body[1:]
        return node

def test_notebook_function_bodies_remain_equivalent():
    root=Path(__file__).resolve().parents[1]
    contracts=json.loads((root/'docs/notebook_function_contract.json').read_text())
    assert len(contracts)>=50
    for contract in contracts:
        tree=ast.parse((root/'src/cyanotrend/core'/f"{contract['module']}.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==contract['function'])
        normalized=ast.dump(Normalize().visit(node),include_attributes=False).replace(", type_params=[]", "")
        assert hashlib.sha256(normalized.encode()).hexdigest()==contract['sha256'],contract

def test_deviations_from_notebook_are_documented():
    root=Path(__file__).resolve().parents[1]
    contracts=json.loads((root/'docs/notebook_function_contract.json').read_text())
    for contract in contracts:
        if not contract['normalized_ast_equal']:
            assert contract.get('deviation') and contract.get('notebook_sha256'),contract

def test_configuration_hash():
    from cyanotrend.core.configuration import processing_config_hash
    # '58f41b2c1318eaf1' is the user's original Colab configuration (CLDICE mask,
    # gas_opt=15). The NASA CyAN parity settings (suite, HABS cloud mask, NOAA
    # clear-water correction and adjacency flag) must hash differently so
    # compact files from the old configuration are never reused.
    # 'c516ccf788c0795a' was the pre-TM 366 pin (repo HEAD 173594165b87). Seven
    # payload keys were added for NOAA TM 366 (2026): reference_document,
    # cloud_mask_version, ci_invalid_kd_rule, ci_invalid_kd_rhos885_max,
    # ci_turbidity_screen, mixed_pixel_masks and mixed_dry_lake_rhos560_min.
    # The hash changes on purpose so compact files built with the older
    # science rules are not reused. COMPACT_SCHEMA was bumped to
    # global-efficient-v2.6.5 when rhos_443 and rhos_510 became output bands,
    # so the pin moved from 'f1dbef72f43c3ab6' to '672f84fd3512afd3'.
    colab = '58f41b2c1318eaf1'
    current = processing_config_hash(1.3, 'USA')
    assert current == '672f84fd3512afd3'
    assert current != colab
    assert processing_config_hash(1.3, 'WORLD') != current
