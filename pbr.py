# SPDX-FileCopyrightText: 2016-2026, Thomas Larsson
#
# SPDX-License-Identifier: GPL-2.0-or-later

import bpy
from mathutils import Vector, Color
from .material import Material, WHITE, GREY, BLACK, isWhite, isBlack
from .error import *
from .utils import *
from .cycles import CyclesTree, averageColor
from .tree import addGroupInput, addGroupOutput, getGroupInput, colorOutput, MixRGB

# ---------------------------------------------------------------------
#   Principled v 2
# ---------------------------------------------------------------------
#   https://projects.blender.org/blender/blender/issues/99447
#
#   PBR slots:
#   3.6                     4.0
#   Base Color              Base Color
#   Subsurface              Subsurface Weight
#   Subsurface Radius       Subsurface Radius
#   -                       Subsurface Scale
#   Subsurface Color        -
#   Subsurface IOR          -
#   Subsurface Anisotropy   -
#   Metallic                Metallic
#   Specular                Specular IOR Level
#   Specular Tint           Specular Tint
#   Roughness               Roughness
#   Anisotropic             Anisotropic
#   Anisotropic Rotation    Anisotropic Rotation
#   Sheen                   Sheen Weight
#   -                       Sheen Roughness
#   Sheen Tint              Sheen Tint
#   Clearcoat               Coat Weight
#   Clearcoat Roughness     Coat Roughness
#   -                       Coat IOR
#   -                       Coat Tint
#   IOR                     IOR
#   Transmission            Transmission Weight
#   Transmission Roughness  -
#   Emission                Emission Color
#   Emission Strength       Emission Strength
#   Alpha                   Alpha
#   Normal                  Normal
#   Clearcoat Normal        Coat Normal
#   Tangent                 Tangent
#   Weight                  Weight

if BLENDER3:
    class PbrSockets:
        SubsurfWeight = "Subsurface"
        Specular = "Specular"
        CoatWeight = "Clearcoat"
        CoatRoughness = "Clearcoat Roughness"
        CoatNormal = "Clearcoat Normal"
        SheenWeight = "Sheen"
        TransmitWeight = "Transmission"
        EmitColor = "Emission"
        TintComponents = 1

    def Tint(x):
        return x
else:
    class PbrSockets:
        SubsurfWeight = "Subsurface Weight"
        Specular = "Specular IOR Level"
        CoatWeight = "Coat Weight"
        CoatRoughness = "Coat Roughness"
        CoatNormal = "Coat Normal"
        SheenWeight = "Sheen Weight"
        TransmitWeight = "Transmission Weight"
        EmitColor = "Emission Color"
        TintComponents = 4

    def Tint(x):
        return (x,x,x,1)

PBR = PbrSockets()
# ---------------------------------------------------------------------
#   PbrTree
# ---------------------------------------------------------------------

class PbrTree(CyclesTree):
    def __init__(self, pbrmat):
        CyclesTree.__init__(self, pbrmat)
        self.pbr = None
        self.type = 'PBR'
        self.translucent = None
        self.metal = 0
        self.metaltex = None


    def __repr__(self):
        return ("<Pbr %s %s %s>" % (self.owner.rna, self.nodes, self.links))


    def buildLayer(self, uvname):
        self.column = 3
        self.buildNormal(uvname)
        if LS.materialMethod == 'EXTENDED_PRINCIPLED':
            self.buildBump(uvname)
            self.buildDetail(uvname)
        self.pbr = self.diffuse = self.addNode("ShaderNodeBsdfPrincipled", col=5)
        self.cycles = self.pbr
        self.linkPBRNormal(self.pbr)
        self.column = 4
        self.buildPBRNode(uvname)
        self.postPBR = False
        self.column = 7
        if LS.materialMethod == 'EXTENDED_PRINCIPLED':
            if self.owner.useTranslucency:
                self.buildTranslucency(uvname)
                self.postPBR = True
            if self.buildMakeup():
                self.postPBR = True
            if self.buildOverlay():
                self.postPBR = True
            if self.buildFlakes():
                self.postPBR = True
            if self.prepareWeighted():
                CyclesTree.buildGlossyOrDualLobe(self)
                self.postPBR = True
            else:
                self.buildGlossyOrDualLobe()
        if self.owner.isRefractive():
            self.buildRefraction()
        if LS.materialMethod == 'EXTENDED_PRINCIPLED':
            if not GS.useSimplifiedCoat:
                if self.buildTopCoat(uvname):
                    self.postPBR = True
            self.buildWeighted()
        self.buildEmission()


    def linkPBRNormal(self, pbr):
        if self.bump:
            self.links.new(self.bump.outputs["Normal"], pbr.inputs["Normal"])
            if hasattr(pbr.inputs, PBR.CoatNormal):
                self.links.new(self.bump.outputs["Normal"], pbr.inputs[PBR.CoatNormal])
        elif self.normal:
            self.links.new(self.normal.outputs["Normal"], pbr.inputs["Normal"])
            if hasattr(pbr.inputs, PBR.CoatNormal):
                self.links.new(self.normal.outputs["Normal"], pbr.inputs[PBR.CoatNormal])


    def linkTranslucency(self, trans):
        fac,factex,texslot = self.getColorTex("getChannelTranslucencyWeight", "NONE", 0)
        self.mixWithActive(fac, factex, texslot, trans)
        if self.metal:
            self.addColumn()
            mix = self.addNode("ShaderNodeMixShader")
            self.linkScalar(self.metaltex, mix, self.metal, 0)
            self.links.new(trans.outputs["BSDF"], mix.inputs[1])
            self.links.new(self.pbr.outputs["BSDF"], mix.inputs[2])
            self.cycles = mix
        for link in self.pbr.inputs[PBR.SubsurfWeight].links:
            self.links.new(link.from_socket, trans.inputs["Fac"])
        self.replaceSlot(self.pbr, PBR.SubsurfWeight, 0.0)
        self.thickness = None
        if BLENDER3:
            self.replaceSlot(self.pbr, "Subsurface Color", (1,1,1,1))
        self.replaceSlot(self.pbr, "Subsurface Radius", (0,0,0))


    def getShellGroup(self, shmat, push):
        from .cgroup import OpaqueShellPbrGroup, RefractiveShellPbrGroup
        if shmat.isRefractive():
            return RefractiveShellPbrGroup(push)
        else:
            return OpaqueShellPbrGroup(push)

    #-------------------------------------------------------------
    #   Cutout
    #-------------------------------------------------------------

    def buildCutout(self):
        if (self.pbr and
            "Alpha" in self.pbr.inputs.keys() and
            not self.postPBR):
            alpha,tex,texslot = self.getColorTex("getChannelCutoutOpacity", "NONE", 1)
            if alpha < 1 or tex:
                self.owner.setTransSettings(None, False, WHITE, alpha)
                self.useCutout = True
            self.linkScalar(tex, self.pbr, alpha, "Alpha", texslot=texslot)
        else:
            CyclesTree.buildCutout(self)

    #-------------------------------------------------------------
    #   Emission
    #-------------------------------------------------------------

    def buildEmission(self):
        if not GS.useEmission:
            return
        elif self.pbr and PBR.EmitColor in self.pbr.inputs.keys() and not self.postPBR:
            color = self.getColor("getChannelEmissionColor", BLACK)
            if not isBlack(color):
                if LS.materialMethod == 'FBX_COMPATIBLE':
                    color,tex,_ = self.getColorTex("getChannelEmissionColor", "COLOR", BLACK)
                    self.linkColor(tex, self.pbr, color, PBR.EmitColor)
                else:
                    self.addEmitColor(self.pbr, PBR.EmitColor)
                if "Emission Strength" in self.pbr.inputs.keys():
                    socket = self.pbr.inputs["Emission Strength"]
                    lum,lumtex = self.getLuminance(socket)
                    self.linkScalar(lumtex, self.pbr, lum, "Emission Strength")
        else:
            CyclesTree.buildEmission(self)
            self.postPBR = True

    #-------------------------------------------------------------
    #   PBR Node
    #-------------------------------------------------------------

    def buildPBRNode(self, uvname):
        self.buildBaseSubsurface()
        self.buildMetallic()
        useTex = not (self.owner.basemix == 0 and self.pureMetal)
        self.buildSpecular(useTex)
        anisotropy = self.buildAnisotropy()
        self.buildRoughness(anisotropy, useTex)
        if LS.materialMethod == 'FBX_COMPATIBLE' or GS.useSimplifiedCoat:
            self.addClearCoat(useTex, uvname)
        self.buildSheen()

    #-------------------------------------------------------------
    #   Base and Subsurface
    #-------------------------------------------------------------

    def buildBaseSubsurface(self):
        from .cycles import findTextureNode
        if not self.isEnabled("Diffuse"):
            color = WHITE
            tint = WHITE
            tex = factex = None
            effect = None
        else:
            color,tex = self.getDiffuseColor()
            effect = self.getValue(["Base Color Effect"], 0)
            tint = self.getColor(["SSS Reflectance Tint"], WHITE)
            fac,factex = self.getFacFromTranslucency()

        self.pbr.inputs[PBR.SubsurfWeight].default_value = 0
        self.diffuseInput = tex
        if (LS.materialMethod == 'FBX_COMPATIBLE' or
            not self.isEnabled("Subsurface")):
            self.linkColor(tex, self.pbr, color, "Base Color")
            return

        transwt,wttex,texslot = self.getColorTex("getChannelTranslucencyWeight", "NONE", 0, isMask=True)
        transcolor,transtex,_ = self.getColorTex(["Translucency Color"], "COLOR", BLACK)

        self.uberTranslucency = self.checkUberTranslucency(effect, color, tex, tint, transwt)
        if self.uberTranslucency and transwt == 0:
            effect = None   # Iray Uber with Translucency Weight 0: a plain diffuse in the diffuse colour
        if effect:
            fac,factex = 1-transwt, wttex
            if self.uberTranslucency and wttex:
                factex = self.addOneMinus(wttex)    # diffuse share 1 - weight x map
                fac = 1
            hasEffect,effnode = self.buildColorEffect(effect, color, tex, tint, fac, factex, self.pbr, facslot=None, colorslot="Base Color", force=self.uberTranslucency)
        if effect and hasEffect:
            sub = self.addNode("ShaderNodeMath", 3)
            sub.operation = 'SUBTRACT'
            sub.inputs[0].default_value = 1
            outfac = ("Intensity Fac" if self.uberTranslucency and effect == 2 else "Transmit Fac")
            self.links.new(effnode.outputs[outfac], sub.inputs[1])
            self.links.new(sub.outputs[0], self.pbr.inputs[PBR.SubsurfWeight])
            transwt = 1
            wttex = sub
            color = WHITE
            tex = effnode
        else:
            self.linkScalar(wttex, self.pbr, transwt, PBR.SubsurfWeight)

        if self.owner.useTranslucency:
            self.linkColor(tex, self.pbr, color, "Base Color")
            return
        elif BLENDER3:
            self.linkColor(tex, self.pbr, color, "Base Color")
            if transwt > 0:
                gamma = self.addGamma(transcolor, transtex, "Gamma", 3.5)
                self.links.new(gamma.outputs["Color"], self.pbr.inputs["Subsurface Color"])
                self.thickness = 1.0
        else:
            if transwt > 0:
                transout = self.getTranslucencyColorOutput(transcolor, transtex, tex is not None)
                mix,a,b,out = self.addMixRgbNode('MIX')
                self.linkScalar(wttex, mix, transwt, 0)
                self.linkColor(tex, mix, color, MixRGB.Color1)
                self.links.new(transout, b)
                self.links.new(out, self.pbr.inputs["Base Color"])
                self.thickness = 1.0
            else:
                self.linkColor(tex, self.pbr, color, "Base Color")

        method = self.owner.getSSSMethod()
        self.pbr.subsurface_method = method
        sss,ssscolor,ssstex,sssmode = self.getSSSColor()

        radius,radtex = self.getSSSRadius(transcolor, ssscolor, ssstex, sssmode)
        radius,ior,aniso = self.fixSSSRadius(radius)
        if not BLENDER3:
            rmax = max(radius)
            if rmax > 0:
                radius /= rmax
            self.pbr.inputs["Subsurface Scale"].default_value = rmax
            if method != 'BURLEY':
                self.pbr.inputs["Subsurface Anisotropy"].default_value = aniso
            elif method == 'RANDOM_WALK_SKIN':
                self.pbr.inputs["Subsurface IOR"].default_value = ior
        elif method != 'BURLEY' and hasattr(self.pbr.inputs, "Subsurface IOR"):
            self.pbr.inputs["Subsurface IOR"].default_value = ior
            self.pbr.inputs["Subsurface Anisotropy"].default_value = aniso
        self.linkColor(radtex, self.pbr, radius, "Subsurface Radius")
        self.column += 1
        self.endSSS()


    def checkUberTranslucency(self, effect, color, tex, tint, transwt):
        """Experimental Iray Uber translucency colour applies to this surface.

        Iray Uber, not thin walled, Extended Principled, and the default build makes the translucency mix with a linked
        base input (a colour-effect group or a diffuse texture). Surfaces with a constant base colour keep today's build.
        """
        if not (GS.skinMethod in ('IRAY_SSS', 'IRAY_VOLUME') and
                LS.materialMethod == 'EXTENDED_PRINCIPLED' and
                self.owner.shader == 'UBER_IRAY' and
                not self.owner.isThinWall and
                not self.owner.useTranslucency and
                not BLENDER3):
            return False
        group = (bool(effect) and (1-transwt) != 0 and not (isWhite(color) and isWhite(tint)))
        return group or (transwt > 0 and tex is not None)


    def addOneMinus(self, tex):
        sub = self.addNode("ShaderNodeMath", self.column-1)
        sub.operation = 'SUBTRACT'
        sub.inputs[0].default_value = 1
        self.links.new(colorOutput(tex), sub.inputs[1])
        return sub


    def getTranslucencyK(self, linkedBase):
        """Per-channel interior reflectance K for the translucency colour, or None for the fixed power 3.5.

        linkedBase: the mix's base input comes from a texture or a colour-effect group. Surfaces with a constant base
        colour keep the fixed power (they are not covered by the tests the switches were verified with).
        """
        if LS.materialMethod != 'EXTENDED_PRINCIPLED' or not linkedBase:
            return None
        if getattr(self, "uberTranslucency", False):
            from .uber_skin_color import interiorK
            return interiorK(self.owner)
        if GS.skinMethod in ('IRAY_SSS', 'IRAY_VOLUME'):
            from .pbr_skin_color import translucencyK
            return translucencyK(self.owner)
        return None


    def getTranslucencyColorOutput(self, transcolor, transtex, linkedBase):
        """Translucency colour as it enters the base colour mix: T^3.5 (default) or T^2 x K (experimental switch)."""
        k = self.getTranslucencyK(linkedBase)
        if k is None:
            gamma = self.addGamma(transcolor, transtex, "Gamma", 3.5)
            return gamma.outputs["Color"]
        square,a,b,out = self.addMixRgbNode('MULTIPLY')
        square.label = "Translucency Squared"
        square.inputs[0].default_value = 1.0
        for socket in (a, b):
            socket.default_value[0:3] = transcolor
            if transtex:
                self.links.new(colorOutput(transtex), socket)
        scale,a,b,kout = self.addMixRgbNode('MULTIPLY')
        scale.label = "Translucency K"
        scale.inputs[0].default_value = 1.0
        self.links.new(out, a)
        b.default_value[0:3] = k
        return kout

    #-------------------------------------------------------------
    #   Metallic
    #-------------------------------------------------------------

    def buildMetallic(self):
        if self.isEnabled("Metallicity"):
            self.metal,self.metaltex,_ = self.getColorTex(["Metallic Weight"], "NONE", 0.0)
            self.linkScalar(self.metaltex, self.pbr, self.metal, "Metallic")
            self.pureMetal = (self.metal == 1 and self.metaltex is None)

    #-------------------------------------------------------------
    #   Specular
    #-------------------------------------------------------------

    def buildSpecular(self, useTex):
        # Specular
        color, coltex = WHITE, None
        strength, strtex = 1.0, None
        refl, refltex = 0.5, None
        if self.owner.shader == 'UBER_IRAY':
            strength,strtex,_ = self.getColorTex("getChannelGlossyLayeredWeight", "NONE", 1.0, False)
            color,coltex,_ = self.getColorTex("getChannelGlossyColor", "COLOR", WHITE, True, useTex)
            if self.owner.basemix == 0:    # Metallic/Roughness
                # principled specular = iray glossy reflectivity * iray glossy layered weight * iray glossy color / 0.8
                refl,refltex,_ = self.getColorTex(["Glossy Reflectivity"], "NONE", 0.5, False, useTex)
                if BLENDER3:
                    refltex = self.mixTexs('MULTIPLY', strtex, refltex)
                    refl = 1.25 * refl * strength
            elif self.owner.basemix == 1:  # Specular/Glossiness
                spec,spectex,_ = self.getColorTex(["Glossy Specular"], "COLOR", WHITE, True, useTex)
                if BLENDER3:
                    # principled specular = iray glossy specular * iray glossy layered weight * 16
                    color,coltex,_ = self.getColorTex(["Glossy Specular"], "COLOR", WHITE, True, useTex)
                    refl = 16 * strength
                    refltex = spectex
                else:
                    refl = averageColor(spec) / 0.078
                    refltex = spectex
        elif self.owner.shader == 'PBRSKIN':
            if self.isEnabled("Dual Lobe Specular"):
                refl,refltex,_ = self.getColorTex(["Dual Lobe Specular Weight"], "NONE", 1.0, False)
        else:
            refl,refltex,_ = self.getColorTex("getChannelGlossyLayeredWeight", "NONE", 1.0, False)
            color,coltex,_ = self.getColorTex("getChannelGlossyColor", "COLOR", WHITE, True, useTex)
        if useTex is None:
            refltex = None

        if BLENDER3:
            spec = clamp(refl*averageColor(color))
            spectex = self.mixTexs('MULTIPLY', refltex, coltex)
            self.linkScalar(spectex, self.pbr, spec, "Specular")
        else:
            self.replaceSlot(self.pbr, "IOR", 1.5)
            if strength == 0:
                refl = 0
            self.linkScalar(refltex, self.pbr, refl, "Specular IOR Level")
            color = strength*Vector(color)
            coltex = self.mixTexs('MULTIPLY', strtex, coltex)
            self.linkColor(coltex, self.pbr, color, "Specular Tint")

    #-------------------------------------------------------------
    #   Anisotropy
    #-------------------------------------------------------------

    def buildAnisotropy(self):
        anisotropy,tex,_ = self.getColorTex(["Glossy Anisotropy"], "NONE", 0)
        if anisotropy > 0:
            self.linkScalar(tex, self.pbr, anisotropy, "Anisotropic")
            anirot,tex,_ = self.getColorTex(["Glossy Anisotropy Rotations"], "NONE", 0)
            value = 0.75 - anirot
            self.linkScalar(tex, self.pbr, value, "Anisotropic Rotation")
        return anisotropy

    #-------------------------------------------------------------
    #   Roughness
    #-------------------------------------------------------------

    def buildRoughness(self, anisotropy, useTex):
        if self.pureMetal:
            self.replaceSlot(self.pbr, PBR.Specular, 0.5)
            self.replaceSlot(self.pbr, PBR.SubsurfWeight, 0.0)
            if BLENDER3:
                self.replaceSlot(self.pbr, "Subsurface Color", (1,1,1,1))
            self.replaceSlot(self.pbr, "Subsurface Radius", (0,0,0))
        if self.owner.shader == 'PBRSKIN':
            if self.pureMetal:
                self.replaceSlot(self.pbr, "Specular Tint", Tint(0.0))
            if self.isEnabled("Dual Lobe Specular"):
                if LS.materialMethod == 'EXTENDED_PRINCIPLED':
                    self.replaceSlot(self.pbr, "Roughness", 0.0)
                else:
                    rough1,rough2,roughtex,ratio = self.getDualRoughness()
                    roughness = rough1*(1-ratio) + rough2*ratio
                    if self.isEnabled("Detail"):
                        detrough, detroughtex,_ = self.getColorTex(["Detail Specular Roughness Mult"], "NONE", 1.0, False)
                        roughness *= detrough
                        roughtex = self.multiplyTexs(detroughtex, roughtex)
                    self.linkScalar(roughtex, self.pbr, roughness, "Roughness")
            else:
                self.replaceSlot(self.pbr, "Roughness", 0.5)
        else:
            if self.pureMetal:
                self.replaceSlot(self.pbr, "Specular Tint", Tint(1.0))
            channel,value,roughness,invert = self.owner.getGlossyRoughness(0.5)
            roughness *= (1 + anisotropy)
            self.addSlot(channel, self.pbr, "Roughness", roughness, value, invert)

    #-------------------------------------------------------------
    #   Clearcoat
    #-------------------------------------------------------------

    def addClearCoat(self, useTex, uvname):
        if self.isEnabled("Top Coat"):
            top,toptex,texslot = self.getColorTex(["Top Coat Weight"], "NONE", 1.0, False, isMask=True)
            rough,roughtex = self.getTopCoatRoughness()
            self.linkScalar(toptex, self.pbr, top, PBR.CoatWeight)
            self.linkScalar(roughtex, self.pbr, rough, PBR.CoatRoughness)
        else:
            self.pbr.inputs[PBR.CoatWeight].default_value = 0
            return
        if BLENDER3:
            return

        color,coltex,_ = self.getColorTex(["Top Coat Color"], "COLOR", WHITE)
        self.linkColor(coltex, self.pbr, color, "Coat Tint")
        lmode = self.getValue(["Top Coat Layering Mode"], 0)
        # [ "Reflectivity", "Weighted", "Fresnel", "Custom Curve" ]
        if lmode == 0:      # Reflectivity
            refl,refltex,_ = self.getColorTex(["Reflectivity", "Top Coat Reflectivity"], "NONE", 0.5, False, useTex)
            ior = 1 + refl
            iortex = refltex
        elif lmode == 2:    # Fresnel
            ior,iortex,_ = self.getColorTex(["Top Coat IOR"], "NONE", 1.5)
        else:               # Weighted, Custom curve
            ior = 1.5
            iortex = None
        if not useTex:
            iortex = None
        self.linkScalar(iortex, self.pbr, ior, "Coat IOR")
        bump,normal = self.getTopCoatBump(uvname)
        self.linkTopCoatBump(bump, normal, self.pbr, "Coat Normal")

    #-------------------------------------------------------------
    #   Sheen
    #-------------------------------------------------------------

    def buildSheen(self):
        if self.isEnabled("Velvet"):
            velvet,tex,texslot = self.getColorTex(["Velvet Strength"], "NONE", 0.0)
            self.linkScalar(tex, self.pbr, velvet, PBR.SheenWeight)

    #-------------------------------------------------------------
    #   Glossy or Dual lobe
    #-------------------------------------------------------------

    def buildGlossyOrDualLobe(self):
        if self.owner.basemix == 2:
            CyclesTree.buildGlossyOrDualLobe(self)
        elif self.isEnabled("Dual Lobe Specular"):
            dualLobeWeight = self.getValue(["Dual Lobe Specular Weight"], 0)
            if dualLobeWeight > 0:
                self.buildDualLobe()
                self.replaceSlot(self.pbr, PBR.Specular, 0)
                self.postPBR = True

    #-------------------------------------------------------------
    #   Refraction
    #-------------------------------------------------------------

    def buildRefraction(self):
        if not self.isEnabled("Transmission"):
            return 0, None
        if LS.materialMethod != 'EXTENDED_PRINCIPLED' or self.owner.isPureRefractive():
            col = self.column
            self.column = 5
            weight,wttex,texslot = self.getColorTex("getChannelRefractionWeight", "NONE", 0.0, isMask=True)
            if weight > 0:
                self.linkScalar(wttex, self.pbr, weight, PBR.TransmitWeight, texslot=texslot)
                self.thickness = 0.0
                self.setRefractivePrincipled(weight, wttex)
            else:
                self.column = col
            return weight,wttex
        else:
            self.postPBR = True
            return CyclesTree.buildRefraction(self)


    def setRefractivePrincipled(self, weight, wttex):
        pbr = self.cycles = self.pbr
        color,coltex,roughness,roughtex = self.getRefractionColor()
        gcolor,gcoltex,_ = self.getColorTex("getChannelGlossyColor", "COLOR", WHITE)
        grough, groughtex,_ = self.getColorTex(["Glossy Roughness"], "NONE", 0, False, maxval=1)
        ior,iortex,_ = self.getColorTex("getChannelIOR", "NONE", 1.45)
        strength,strtex,texslot = self.getColorTex("getChannelGlossyLayeredWeight", "NONE", 1.0, False, isMask=True)
        self.postPBR = True
        tint = None
        if self.getValue(["Share Glossy Inputs"], False):
            tint = Tint(1.0)

        if self.owner.isThinWall:
            # if thin walled is on then there's no volume
            # and we use the clearcoat channel for reflections
            #
            # BLENDER 3:
            #   principled transmission = iray refraction weight
            #   principled ior = 1.0
            #   principled clearcoat = (iray refraction index - 1) * 5
            #   if iray share glossy inputs == on
            #       principled base color = iray glossy color
            #       principled transmission roughness = iray glossy roughness
            #       principled clearcoat roughness = iray glossy roughness
            #   else
            #       principled base color = iray refraction color
            #       principled transmission roughness = iray refraction roughness
            #       principled clearcoat roughness = iray glossy roughness
            #
            # BLENDER 4:
            #   principled transmission = iray refraction weight
            #   principled ior = 1
            #   principled roughness = 0
            #   if iray share glossy inputs == on
            #       principled base color = iray glossy color
            #       principled roughness = iray glossy roughness
            #   else
            #       principled base color = iray refraction color
            #       principled roughness = iray refraction roughness
            #   principled coat tint = iray glossy color
            #   principled coat roughness = iray glossy roughness
            #   coat weight = iray glossy layered weight
            #   coat roughness = iray glossy roughness
            #   coat ior = iray refraction index
            #   coat tint = iray glossy color
            #
            # BLENDER 5.2
            #   principled thin wall == on
            #   principled transmission = iray refraction weight
            #   principled ior = iray refraction index
            #   principled roughness = iray refraction roughness
            #   if iray share glossy inputs == on
            #       principled base color = iray glossy color
            #       principled specular tint = iray glossy color
            #   else
            #       principled base color = iray refraction color
            #   principled specular tint = iray glossy color

            self.owner.setTransSettings(True, False, color, 0.1)
            hasThinWall = ("Thin Wall" in pbr.inputs.keys())
            if BLENDER3:
                self.replaceSlot(pbr, "IOR", 1.0)
                self.replaceSlot(pbr, "Roughness", 0.0)
                self.replaceSlot(pbr, "Specular", 0.5)
                self.linkScalar(roughtex, pbr, roughness, "Transmission Roughness")
                clearcoat = (ior-1)*5
                self.removeLink(pbr, "Clearcoat")
                self.linkScalar(strtex, pbr, clearcoat, "Clearcoat")
                self.removeLink(pbr, "Clearcoat Roughness")
                self.linkScalar(groughtex, pbr, grough, "Clearcoat Roughness",)
            elif hasThinWall:
                self.replaceSlot(pbr, "Thin Wall", True)
                self.removeLink(pbr, "IOR")
                self.linkScalar(iortex, pbr, ior, "IOR")
                self.removeLink(pbr, "Roughness")
                self.linkScalar(roughtex, pbr, roughness, "Roughness")
                self.linkColor(gcoltex, pbr, gcolor, "Specular Tint")
                tint = None
            else:
                self.replaceSlot(pbr, "IOR", 1.0)
                self.removeLink(pbr, "Roughness")
                self.linkScalar(roughtex, pbr, roughness, "Roughness")
                self.removeLink(pbr, "Coat Weight")
                self.linkScalar(strtex, pbr, strength, "Coat Weight")
                self.removeLink(pbr, "Coat IOR")
                self.linkScalar(iortex, pbr, ior, "Coat IOR")
                self.removeLink(pbr, "Coat Tint")
                self.linkColor(gcoltex, pbr, gcolor, "Coat Tint")
                tint = None
                self.removeLink(pbr, "Coat Roughness")
                self.linkScalar(groughtex, pbr, grough, "Coat Roughness")

            if LS.materialMethod == 'EXTENDED_PRINCIPLED':
                from .cgroup import RayClipGroup
                clip = self.addGroup(RayClipGroup, "DAZ Ray Clip", col=6)
                self.links.new(pbr.outputs["BSDF"], clip.inputs["Shader"])
                self.linkColor(coltex, clip, color, "Color")
                self.cycles = clip

        elif self.owner.isVolume():
            self.owner.setTransSettings(True, False, color, 0.1)
            self.replaceSlot(pbr, "Metallic", 0)
            self.replaceSlot(pbr, PBR.Specular, 0)
            self.replaceSlot(pbr, "IOR", 1.0)
            self.replaceSlot(pbr, "Roughness", 0.0)

        else:
            # principled transmission = 1
            # principled metallic = 0
            # principled specular = 0.5
            # specular tint = iray glossy color * iray glossy layered weight
            # principled ior = iray refraction index
            # principled roughness = iray glossy roughness
            self.owner.setTransSettings(True, False, color, 0.2)
            self.replaceSlot(pbr, "Metallic", 0)
            self.replaceSlot(pbr, PBR.Specular, 0.5)
            self.removeLink(pbr, "IOR")
            self.linkScalar(iortex, pbr, ior, "IOR")
            self.removeLink(pbr, "Roughness")
            self.setRoughness(pbr, "Roughness", roughness, roughtex, square=False)
            if not BLENDER3:
                self.removeLink(pbr, "Specular Tint")
                tint = self.compProd(color, (strength, strength, strength))
                tinttex = self.mixTexs('MULTIPLY', coltex, strtex)
                self.linkColor(tinttex, pbr, tint, "Specular Tint")
                tint = None
            transcolor,transtex,_ = self.getColorTex(["Transmitted Color"], "COLOR", BLACK)
            dist = self.getValue(["Transmitted Measurement Distance"], 0.0)
            if not (isBlack(transcolor) or isWhite(transcolor) or dist == 0.0):
                coltex = self.mixTexs('MULTIPLY', coltex, transtex)
                color = self.compProd(color, transcolor)

        self.removeLink(pbr, "Base Color")
        self.linkColor(coltex, pbr, color, "Base Color")
        self.replaceSlot(pbr, PBR.SubsurfWeight, 0)
        if BLENDER3:
            self.removeLink(pbr, "Subsurface Color")
            pbr.inputs["Subsurface Color"].default_value[0:3] = WHITE
        if tint:
            self.replaceSlot(pbr, "Specular Tint", tint)
        self.addColumn()

    #-------------------------------------------------------------
    #   Utilities
    #-------------------------------------------------------------

    def mixShaders(self, weight, wttex, node1, node2):
        mix = self.addNode("ShaderNodeMixShader", size=5)
        mix.inputs[0].default_value = weight
        if wttex:
            self.links.new(colorOutput(wttex), mix.inputs[0])
        self.links.new(node1.outputs[0], mix.inputs[1])
        self.links.new(node2.outputs[0], mix.inputs[2])
        return mix


    def setPBRValue(self, slot, value, default, maxval=0):
        if isinstance(default, Vector):
            if isinstance(value, (int, float)):
                value = Vector((value,value,value))
            self.pbr.inputs[slot].default_value[0:3] = value
        else:
            value = averageColor(value)
            if maxval and value > maxval:
                value = maxval
            self.pbr.inputs[slot].default_value = value

