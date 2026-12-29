# -*- coding: utf-8 -*-
# begin of say polish numbers
def dajDlugoscNapisu(napis):
 dlugosc=len(napis)
 return dlugosc

def dajZnakNapisu(napis, indeks):
 if (indeks>0) and (indeks<=len(napis)):
  znak=napis[(indeks-1)]
 else:
  znak=chr(0)
 return str(znak)

def dajFragmentNapisu(napis, indeks, dlugoscFragmentu):
 dlugoscNapisu=len(napis)
 fragment=''
 if (indeks>0) and (indeks<=dlugoscNapisu):
  if ((indeks+dlugoscFragmentu-1)>0) and ((indeks+dlugoscFragmentu-1)<=dlugoscNapisu):
   if (indeks<=(indeks+dlugoscFragmentu-1)):
    fragment=napis[(indeks-1):((indeks-1)+dlugoscFragmentu)]
 return fragment

def dajPolaczoneNapisy(napisPierwszy, napisDrugi):
 napis=str(napisPierwszy)+str(napisDrugi)
 return napis

def napisySaTakieSame(napisPierwszy, napisDrugi):
 dlugoscPierwsza=len(napisPierwszy)
 dlugoscDruga=len(napisDrugi)
 takieSame=False
 indeks=0
 if dlugoscPierwsza==dlugoscDruga:
  takieSame=True
  indeks=1
  while (indeks<=dlugoscPierwsza) and takieSame:
   if dajZnakNapisu(napisPierwszy, indeks)==dajZnakNapisu(napisDrugi, indeks):
    indeks=indeks+1
   else:
    takieSame=False
 return takieSame

def wartosciaNapisuJestPoprawnaLiczbaNaturalna(napis):
 indeks=0
 dlugosc=dajDlugoscNapisu(napis)
 jestLiczba=False
 znak=chr(0)
 if dlugosc>0:
  indeks=1
  jestLiczba=True
  while (indeks<=dlugosc) and jestLiczba:
   znak=dajZnakNapisu(napis, indeks)
   if (str(znak)>='0') and (str(znak)<='9'):
    indeks=indeks+1
   else:
    jestLiczba=False
 return jestLiczba

def dajLiczbeBezNieznaczacychZerNaPoczatku(napis):
 napis_1=''
 indeks=0
 dlugosc=dajDlugoscNapisu(napis)
 jeszcze=False
 if wartosciaNapisuJestPoprawnaLiczbaNaturalna(napis):
  indeks=1
  jeszcze=True
  while (indeks<dlugosc) and jeszcze:
   if (dajZnakNapisu(napis, indeks)=='0'):
    indeks=indeks+1
   else:
    jeszcze=False
  napis_1=dajFragmentNapisu(napis, indeks, dlugosc-indeks+1)
 return napis_1

def dajPostacSlownaJednejCyfry(znak):
 napis=''
 if znak=='0':
  napis='zero'
 if znak=='1':
  napis='jeden'
 if znak=='2':
  napis='dwa'
 if znak=='3':
  napis='trzy'
 if znak=='4':
  napis='cztery'
 if znak=='5':
  napis='pięć'
 if znak=='6':
  napis='sześć'
 if znak=='7':
  napis='siedem'
 if znak=='8':
  napis='osiem'
 if znak=='9':
  napis='dziewięć'
 return napis

def dajPostacSlownaDziesiatki(znak):
 napis=''
 if znak=='1':
  napis='dziesięć'
 if znak=='2':
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'dzieścia')
 if znak=='3':
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'dzieści')
 if znak=='4':
  napis=dajPolaczoneNapisy(dajFragmentNapisu(dajPostacSlownaJednejCyfry(znak), 1, dajDlugoscNapisu(dajPostacSlownaJednejCyfry(znak))-1), 'dzieści')
 if (znak>='5') and (znak<='9'):
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'dziesiąt')
 return napis

def dajPostacSlownaNascie(znak):
 napis=''
 if (znak=='1') or (znak=='4'):
  napis=dajPolaczoneNapisy(dajFragmentNapisu(dajPostacSlownaJednejCyfry(znak), 1, dajDlugoscNapisu(dajPostacSlownaJednejCyfry(znak))-1), 'naście')
 if (znak=='2') or (znak=='3') or (znak=='7') or (znak=='8'):
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'naście')
 if znak=='6':
  napis='szesnaście'
 if (znak=='5') or (znak=='9'):
  napis=dajPolaczoneNapisy(dajFragmentNapisu(dajPostacSlownaJednejCyfry(znak), 1, dajDlugoscNapisu(dajPostacSlownaJednejCyfry(znak))-1), 'tnaście')
 return napis

def dajPostacSlownaLiczbyDwucyfrowej(napis):
 napis_1=''
 napis_2=''
 napis_3=''
 znak_1=chr(0)
 znak_2=chr(0)
 if dajDlugoscNapisu(napis)==2:
  if wartosciaNapisuJestPoprawnaLiczbaNaturalna(napis):
   znak_1=dajZnakNapisu(napis, 1)
   znak_2=dajZnakNapisu(napis, 2)
   if (str(znak_1)>='1') and (str(znak_1)<='9') and (str(znak_2)=='0'):
    napis_1=dajPostacSlownaDziesiatki(znak_1)
   else:
    if (str(znak_2)>='1') and (str(znak_2)<='9'):
     if (str(znak_1)=='0'):
      napis_1=dajPostacSlownaJednejCyfry(znak_2)
     if (str(znak_1)=='1'):
      napis_1=dajPostacSlownaNascie(znak_2)
     if (str(znak_1)>='2') and (str(znak_1)<='9'):
      napis_2=dajPostacSlownaDziesiatki(znak_1)
      napis_3=dajPostacSlownaJednejCyfry(znak_2)
      if (dajDlugoscNapisu(napis_2)==0) or (dajDlugoscNapisu(napis_3)==0):
       napis_1=dajPolaczoneNapisy(napis_2, napis_3)
      else:
       napis_1=dajPolaczoneNapisy(dajPolaczoneNapisy(napis_2, ' '), napis_3)
 return napis_1

def dajPostacSlownaSetki(znak):
 napis=''
 if znak=='1':
  napis='sto'
 if znak=='2':
  napis='dwieście'
 if (znak=='3') or (znak=='4'):
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'sta')
 if (znak>='5') and (znak<='9'):
  napis=dajPolaczoneNapisy(dajPostacSlownaJednejCyfry(znak), 'set')
 return napis

def dajPostacSlownaLiczbyTrzycyfrowej(napis):
 napis_1=''
 znak=chr(0)
 if dajDlugoscNapisu(napis)==3:
  if wartosciaNapisuJestPoprawnaLiczbaNaturalna(napis):
   znak=dajZnakNapisu(napis, 1)
   napis_1=dajPostacSlownaLiczbyDwucyfrowej(dajFragmentNapisu(napis, 2, 2))
   if (znak>='1') and (znak<='9'):
    if dajDlugoscNapisu(napis_1)==0:
     napis_1=dajPostacSlownaSetki(znak)
    else:
     napis_1=dajPolaczoneNapisy(dajPolaczoneNapisy(dajPostacSlownaSetki(znak), ' '), napis_1)
 return napis_1

def dajOdmianeTysiaca(znak):
 odmiana=''
 if znak=='1':
  odmiana='tysiąc'
 if (znak>='2') and (znak<='4'):
  odmiana='tysiące'
 if (znak=='0') or ((znak>='5') and (znak<='9')):
  odmiana='tysięcy'
 return odmiana

def dajOdmianeLiona(napis, znak):
 odmiana=''
 if dajDlugoscNapisu(napis)>0:
  if znak=='1':
   odmiana='lion'
  if (znak>='2') and (znak<='4'):
   odmiana='liony'
  if (znak=='0') or ((znak>='5') and (znak<='9')):
   odmiana='lionów'
  if dajDlugoscNapisu(odmiana)>0:
   odmiana=dajPolaczoneNapisy(napis, odmiana)
 return odmiana

def dajOdmianeLiarda(napis, znak):
 odmiana=''
 if dajDlugoscNapisu(napis)>0:
  if znak=='1':
   odmiana='liard'
  if (znak>='2') and (znak<='4'):
   odmiana='liardy'
  if (znak=='0') or ((znak>='5') and (znak<='9')):
   odmiana='liardów'
  if dajDlugoscNapisu(odmiana)>0:
   odmiana=dajPolaczoneNapisy(napis, odmiana)
 return odmiana

def dajOdmianeMiliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('mi', znak)
 return odmiana

def dajOdmianeMiliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('mi', znak)
 return odmiana

def dajOdmianeBiliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('bi', znak)
 return odmiana

def dajOdmianeBiliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('bi', znak)
 return odmiana

def dajOdmianeTryliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('try', znak)
 return odmiana

def dajOdmianeTryliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('try', znak)
 return odmiana

def dajOdmianeKwadryliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('kwadry', znak)
 return odmiana

def dajOdmianeKwadryliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('kwadry', znak)
 return odmiana

def dajOdmianeKwintyliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('kwinty', znak)
 return odmiana

def dajOdmianeKwintyliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('kwinty', znak)
 return odmiana

def dajOdmianeSekstyliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('seksty', znak)
 return odmiana

def dajOdmianeSekstyliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('seksty', znak)
 return odmiana

def dajOdmianeSeptyliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('septy', znak)
 return odmiana

def dajOdmianeSeptyliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('septy', znak)
 return odmiana

def dajOdmianeOktyliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('okty', znak)
 return odmiana

def dajOdmianeOktyliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('okty', znak)
 return odmiana

def dajOdmianeNonyliona(znak):
 odmiana=''
 odmiana=dajOdmianeLiona('nony', znak)
 return odmiana

def dajOdmianeNonyliarda(znak):
 odmiana=''
 odmiana=dajOdmianeLiarda('nony', znak)
 return odmiana

def dajOdmianeTysiecy(znak, licznik):
 odmiana=''
 if (znak>='0') and (znak<='9'):
  if licznik==0:
   odmiana=dajOdmianeTysiaca(znak)
  if licznik==1:
   odmiana=dajOdmianeMiliona(znak)
  if licznik==2:
   odmiana=dajOdmianeMiliarda(znak)
  if licznik==3:
   odmiana=dajOdmianeBiliona(znak)
  if licznik==4:
   odmiana=dajOdmianeBiliarda(znak)
  if licznik==5:
   odmiana=dajOdmianeTryliona(znak)
  if licznik==6:
   odmiana=dajOdmianeTryliarda(znak)
  if licznik==7:
   odmiana=dajOdmianeKwadryliona(znak)
  if licznik==8:
   odmiana=dajOdmianeKwadryliarda(znak)
  if licznik==9:
   odmiana=dajOdmianeKwintyliona(znak)
  if licznik==10:
   odmiana=dajOdmianeKwintyliarda(znak)
  if licznik==11:
   odmiana=dajOdmianeSekstyliona(znak)
  if licznik==12:
   odmiana=dajOdmianeSekstyliarda(znak)
  if licznik==13:
   odmiana=dajOdmianeSeptyliona(znak)
  if licznik==14:
   odmiana=dajOdmianeSeptyliarda(znak)
  if licznik==15:
   odmiana=dajOdmianeOktyliona(znak)
  if licznik==16:
   odmiana=dajOdmianeOktyliarda(znak)
  if licznik==17:
   odmiana=dajOdmianeNonyliona(znak)
  if licznik==18:
   odmiana=dajOdmianeNonyliarda(znak)
 return odmiana

def dajGrupe(wartoscGrupy):
 napis=''
 dlugosc=dajDlugoscNapisu(wartoscGrupy)
 if dlugosc==1:
  napis=dajPostacSlownaJednejCyfry(dajZnakNapisu(wartoscGrupy, 1))
 if dlugosc==2:
  napis=dajPostacSlownaLiczbyDwucyfrowej(wartoscGrupy)
 if dlugosc==3:
  napis=dajPostacSlownaLiczbyTrzycyfrowej(wartoscGrupy)
 return napis

def podpiszGrupe(numerGrupy, wartoscGrupy):
 napis=''
 znak=chr(0)
 dlugosc=dajDlugoscNapisu(wartoscGrupy)
 if (dlugosc>0) and (dlugosc<=3):
  znak=dajZnakNapisu(wartoscGrupy, dajDlugoscNapisu(wartoscGrupy))
  if (not (napisySaTakieSame(wartoscGrupy, '1'))) and (znak=='1'):
   znak='0'
  # 12, 13 and 14 take the same form as 5: "dwanaście tysięcy", but "dwadzieścia dwa tysiące".
  if dajZnakNapisu(wartoscGrupy, dlugosc-1)=='1':
   znak='0'
  napis=dajOdmianeTysiecy(znak, numerGrupy-2)
 return napis

def dajNapisZLiczbaWPostaciSlownej(napis):
 napis_1=''
 dlugosc=0
 numerGrupy=0
 ileGrup=0
 wartoscGrupy=''
 dlugosc=dajDlugoscNapisu(napis)
 if wartosciaNapisuJestPoprawnaLiczbaNaturalna(napis):
  if dlugosc>60:
   # There is no name for the first group, and leaving it out would give a wrong number.
   return ' '.join(dajPostacSlownaJednejCyfry(znak) for znak in napis)
  ileGrup=int((dlugosc-1)/3)+1
  for numerGrupy in range(1, (ileGrup+1)):
   if napisySaTakieSame(napis, '0'):
    wartoscGrupy=napis
   else:
    if numerGrupy==1:
     wartoscGrupy=dajFragmentNapisu(napis, 1, dlugosc-((ileGrup-1)*3))
    else:
     wartoscGrupy=dajFragmentNapisu(napis, dlugosc-((ileGrup-numerGrupy+1)*3)+1, 3)
    wartoscGrupy=dajLiczbeBezNieznaczacychZerNaPoczatku(wartoscGrupy)
    if napisySaTakieSame(wartoscGrupy, '0'):
     wartoscGrupy=''
   if (not napisySaTakieSame(wartoscGrupy, '1')) or (numerGrupy==ileGrup) or (numerGrupy<=(ileGrup-20)):
    if (not napisySaTakieSame(wartoscGrupy, '')) and (numerGrupy>1):
     napis_1=dajPolaczoneNapisy(napis_1, ' ')
    napis_1=dajPolaczoneNapisy(napis_1, dajGrupe(wartoscGrupy))
   if (not napisySaTakieSame(wartoscGrupy, '')) and (numerGrupy<ileGrup):
    if ((not napisySaTakieSame(wartoscGrupy, '1')) and (numerGrupy>(ileGrup-20))) or (numerGrupy>1):
     napis_1=dajPolaczoneNapisy(napis_1, ' ')
    napis_1=dajPolaczoneNapisy(napis_1, podpiszGrupe((ileGrup-numerGrupy+1), wartoscGrupy))
 return napis_1

def dajNapisZLiczbamiWPostaciSlownej(napis):
 napis_1=''
 poprzedni=0
 indeks=1
 dlugosc=dajDlugoscNapisu(napis)
 znak=chr(0)
 jeszcze=False
 while indeks<=dlugosc:
  poprzedni=indeks
  jeszcze=True
  while (indeks<=dlugosc) and jeszcze:
   znak=dajZnakNapisu(napis, indeks)
   if (str(znak)>='0') and (str(znak)<='9'):
    jeszcze=False
   else:
    indeks=indeks+1
  napis_1=dajPolaczoneNapisy(napis_1, dajFragmentNapisu(napis, poprzedni, indeks-poprzedni))
  poprzedni=indeks
  jeszcze=True
  while (indeks<=dlugosc) and jeszcze:
   znak=dajZnakNapisu(napis, indeks)
   if (str(znak)=='0'):
    indeks=indeks+1
    napis_1=napis_1+" zero "
   else:
    jeszcze=False
  poprzedni=indeks
  jeszcze=True
  while (indeks<=dlugosc) and jeszcze:
   znak=dajZnakNapisu(napis, indeks)
   if (str(znak)>='0') and (str(znak)<='9'):
    indeks=indeks+1
   else:
    jeszcze=False
# if (indeks-poprzedni)==1:
#  napis_1=dajPolaczoneNapisy(napis_1, (dajFragmentNapisu(napis, poprzedni, (indeks-poprzedni))))
# else:
  napis_1=dajPolaczoneNapisy(napis_1, dajNapisZLiczbaWPostaciSlownej(dajFragmentNapisu(napis, poprzedni, (indeks-poprzedni))))
 return napis_1

# end of say polish numbers
