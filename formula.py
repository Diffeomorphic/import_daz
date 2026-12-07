# SPDX-FileCopyrightText: 2016-2026, Thomas Larsson
#
# SPDX-License-Identifier: GPL-2.0-or-later

import bpy
from mathutils import *
from .error import DazError, reportError
from .utils import *

#-------------------------------------------------------------
#   Formula
#-------------------------------------------------------------

class Formula:

    def __init__(self):
        self.formulas = []
        self.built = False


    def parse(self, struct):
        if (LS.useFormulas and
            "formulas" in struct.keys()):
            self.formulas = struct["formulas"]


    def build(self, context, inst):
        return
        from .modifier import Morph
        for formula in self.formulas:
            ref,key,value = self.computeFormula(formula)
            if ref is None:
                continue
            asset = self.getAsset(ref)
            if asset is None:
                continue
            if key == "value" and isinstance(asset, Morph):
                asset.build(context, inst, value)


    def buildBakedFormulas(self, context, inst):
        for formula in self.formulas:
            ref,key,value = self.computeFormula(formula)
            if key == "value":
                buildBakedMorph(inst, ref, value)


    def postbuild(self, context, inst):
        from .modifier import Morph
        from .node import Node
        if not LS.useMorphOnly:
            return
        for formula in self.formulas:
            ref,key,value = self.computeFormula(formula)
            if ref is None:
                continue
            asset = self.getAsset(ref)
            if isinstance(asset, Morph):
                pass
            elif isinstance(asset, Node):
                inst = asset.getInstance(ref, self.caller)
                if inst:
                    inst.formulate(key, value)


    def computeFormula(self, formula):
        if len(formula["operations"]) != 3:
            return None,None,0
        stack = []
        for struct in formula["operations"]:
            op = struct["op"]
            if op == "push":
                if "url" in struct.keys():
                    url = struct["url"]
                    if not url:
                        return None,None,0
                    ref,key = self.getRefKey(url)
                    if ref is None or key != "value":
                        return None,None,0
                    asset = self.getAsset(ref)
                    if not hasattr(asset, "value") or asset.value is None:
                        return None,None,0
                    stack.append(asset.value)
                elif "val" in struct.keys():
                    data = struct["val"]
                    stack.append(data)
                else:
                    reportError("Cannot push %s" % struct.keys(), trigger=(1,5), force=True)
            elif op == "mult":
                x = stack[-2]*stack[-1]
                stack = stack[:-2]
                stack.append(x)
            elif op == "neg":
                stack[-1] *= -1
            else:
                reportError("Unknown formula %s %s" % (op, struct.items()), trigger=(1,5), force=True)


        if len(stack) == 1:
            ref,key = self.getRefKey(formula["output"])
            return ref,key,stack[0]
        else:
            raise DazError("Stack error %s" % stack)
            return None,None,0


    def evalFormulas(self, rig, mesh, force):
        success = False
        exprs = {}
        rig2 = rig
        for formula in self.formulas:
            rig2 = self.evalFormula(formula, exprs, rig, mesh, force)
        if not exprs and GS.verbosity > 3 and self.formulas:
            print("Could not parse formulas", self.formulas)
        return exprs,rig2

    Genesis = [
        "Genesis",
        "Genesis2Female",
        "Genesis2Male",
        "Genesis3Female",
        "Genesis3Male",
        "Genesis8Female",
        "Genesis8Male",
        "Genesis8_1Female",
        "Genesis8_1Male",
        "Genesis9",
    ]

    def evalFormula(self, formula, exprs, rig, mesh, force):
        from .bone import getMappedBone, Bone
        from .modifier import ChannelAsset
        output,channel,fileref,url = self.getPropAndType(formula["output"], rig)
        pb = None
        rig2 = rig
        if channel == "value":
            if mesh is None and rig is None and force:
                if GS.verbosity > 2:
                    print("Cannot drive properties", output)
                    print("  ", unquote(formula["output"]))
                return rig2
        elif output in self.Genesis:
            output = "RIG"
        elif rig and rig.type != 'ARMATURE':
            if rig.name == output:
                output = "RIG"
            else:
                output = None
        elif rig and url.lower() == dazRna(rig).DazId.lower():
            output = "RIG"
        elif rig and rig.type == 'ARMATURE':
            output1 = getMappedBone(output, rig, mesh)
            if output1 and output1 in rig.pose.bones.keys():
                output = output1
            elif output1 == "RIG":
                output = "RIG"
            else:
                asset = self.getAsset(url)
                if isinstance(asset, Bone) and asset.instances:
                    inst = list(asset.instances.values())[0]
                    rig2 = inst.figure.rna
                    pb = inst.rna
                    #LS.otherRigBones["%s => %s/%s" % (rig.name, rig2.name, pb.name)] = True
                    reportError("Found bone in other rig: %s/%s (%s)" % (rig2.name, pb.name, output), trigger=(3,5))
                    #return False
                else:
                    reportError("Missing bone (evalFormula): %s" % output)
                    return rig

        path,idx,default = self.parseChannel(channel)
        expr = setFormulaExpr(exprs, output, path, channel, idx, fileref)
        if "stage" in formula.keys():
            self.evalStage(formula, expr, rig, mesh)
        else:
            self.evalOperations(formula, expr, rig, mesh)
        return rig2


    def evalStage(self, formula, expr, rig, mesh):
        from .bone import getMappedBone
        if GS.onShapekeyDrivers == 'OPTIMIZE_JCM':
            ignore = ["JCMs On",
                      "BaseFlexions",
                      "body_basejointcorrectives",
                      "body_ctrl_FlexionAutoStrength",
                      "facs_ctrl_FACSDetailStrength",]
        else:
            ignore = []
        if formula["stage"] == "mult":
            opers = formula["operations"]
            key,type,path,comp = self.evalUrl(opers[0], rig)
            if key in ignore or not key:
                pass
            elif type == "value":
                if not expr.props:
                    target = ExprTarget(key, type, comp)
                    expr.props.append(target)
                target = expr.props[0]
                target.mults.append(key)
            elif comp >= 0 and rig:
                bname = getMappedBone(key, rig, mesh)
                if bname in rig.pose.bones.keys():
                    if expr.bone is None:
                        expr.bone = ExprTarget(bname, type, comp)
                    expr.bone.mults.append((bname, path, comp))


    def evalOperations(self, formula, expr, rig, mesh):
        from .bone import getMappedBone
        opers = formula["operations"]
        prop,type,path,comp = self.evalUrl(opers[0], rig)
        if type == "value":
            target = ExprTarget(prop, type, -1)
            expr.props.append(target)
        else:
            bname = getMappedBone(prop, rig, mesh)
            if expr.bone is None:
                target = expr.bone = ExprTarget(bname, type, comp)
            else:
                target = expr.bone2 = ExprTarget(bname, type, comp)
        expr.path = path
        self.evalMainOper(opers, target)


    def evalUrl(self, oper, rig):
        url = oper.get("url", "")
        if not url:
            print("Operation without URL: %s" % oper)
            return "", "value" , "", 0
        prop,type,_fileref,_url = self.getPropAndType(url, rig)
        path,comp,default = self.parseChannel(type)
        return prop,type,path,comp


    def getPropAndType(self, string, rig):
        before,type = string.rsplit("?",1)
        bname,url = before.split(":",1)
        fileref,prop = url.split("#")
        bname = unquote(bname)
        prop = unquote(prop)
        if prop.startswith("CTRLMD"):
            prop = "%s:%s" % (bname, prop)
        return prop,type,unquote(fileref),url


    def evalMainOper(self, opers, target):
        if len(opers) == 1:
            target.factor = 1
            return
        oper = opers[-1]
        op = oper["op"]
        if op == "mult":
            target.factor = opers[1]["val"]
        elif op == "neg":
            target.factor = -1
        elif op == "spline_tcb":
            target.points = [opers[n]["val"] for n in range(1,len(opers)-2)]
            target.spline = "TCB"
        elif op == "spline_linear":
            target.points = [opers[n]["val"] for n in range(1,len(opers)-2)]
            target.spline = "Linear"
        else:
            reportError("Unknown formula %s" % opers, trigger=(2,6))
            return


    def parseChannel(self, channel):
        if channel == "value":
            return channel, 0, 0.0
        elif channel == "general_scale":
            channel = "scale/general"
        data = channel.split("/")
        if len(data) != 2:
            return channel, 0, 0.0
        attr,comp = data
        idx = getIndex(comp)
        if attr in ["rotation", "translation", "center_point", "end_point"]:
            default = Zero
        elif attr == "scale":
            default = One
        elif attr in ["orientation"]:
            return None, 0, Zero
        else:
            msg = ("Unknown attribute: %s" % attr)
            reportError(msg)
        return attr, idx, default


    def getRefKey(self, string):
        base = string.split(":",1)[-1]
        return base.rsplit("?",1)

#-------------------------------------------------------------
#   Baked morphs
#-------------------------------------------------------------

def buildBakedMorph(inst, ref, value):
    from .driver import removeModifiers, addDriverVar
    from .selector import setActivated
    rig = inst.getRig()
    if rig and isinstance(value, (int, float)) and value != 0:
        value = float(value)
        file,raw = ref.rsplit("#",1)
        file = unquote(file)
        raw = rawProp(raw)
        final = finalProp(raw)
        rig.data[final] = value + rig.data.get(final, 0.0)
        if file not in dazRna(rig).DazBakedFiles.keys():
            pg = addNamedProp(dazRna(rig).DazBakedFiles, file)
            pg.f = value
            if GS.verbosity > 2 and not ES.easy:
                print("Baked morph file (%s): %s" % (rig.name, file))
        pgs = dazRna(rig).DazBaked
        if raw not in pgs.keys():
            pg = addNamedProp(pgs, raw)
            pg.text = raw
        pgs = dazRna(rig).DazBakedValue
        pg = pgs.get(raw)
        if pg is None:
            pg = addNamedProp(pgs, raw)
            pg.f = value
        else:
            pg.f += value

#-------------------------------------------------------------
#   Formula
#-------------------------------------------------------------

class ExprTarget:
    def __init__(self, key, type, comp):
        self.key = key
        self.type = type.rsplit("/",1)[0]
        self.comp = comp
        self.factor = 0.0
        self.points = []
        self.mults = []
        self.spline = None


    def __repr__(self):
        return "<ExprTarget %s %s %d %.3f %s %s>" % (self.key, self.type, self.comp, self.factor, self.points, self.mults)


    def getFactor(self, ignoreSpline=True):
        if (not self.points or
            (ignoreSpline and self.spline == "Linear")):
            return self.factor
        else:
            x0 = y0 = None
            for n,point in enumerate(self.points):
                x,y = point[0:2]
                if x == 0 and y == 0:
                    x0 = x
                    y0 = y
                    n0 = n
                    break
            if x0 is None:
                return self.factor
            if n0 == 0:
                x1,y1 = self.points[-1][0:2]
            else:
                x1,y1 = self.points[0][0:2]
            factor = (y1-y0)/(x1-x0)
            return factor


class Expression:
    def __init__(self):
        self.props = []
        self.bone = None
        self.bone2 = None
        self.path = None
        self.asset = None

    def __repr__(self):
        return "<Expression\n  %s\n  %s\n  %s\n  %s\n  %s>" % (self.props, self.bone, self.bone2, self.path, self.asset)

    def multFactors(self, factor):
        for target in self.props:
            target.factor *= factor
        if self.bone:
            self.bone.factor *= factor


def setFormulaExpr(exprs, output, path, channel, idx, fileref=""):
    if output not in exprs.keys():
        exprs[output] = {"*fileref" : (fileref, channel)}
    if path not in exprs[output].keys():
        exprs[output][path] = {}
    if idx not in exprs[output][path].keys():
        exprs[output][path][idx] = Expression()
    return exprs[output][path][idx]
