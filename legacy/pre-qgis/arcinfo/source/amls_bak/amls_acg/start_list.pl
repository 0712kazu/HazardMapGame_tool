$inf=$ARGV[0];
open(IN,"$inf") || die "Can't open $inf\n";
$aml=$ARGV[1];
$style=$ARGV[2];
while(<IN>){
	s/\s+$//;
	s/\'//g;
	@fld=split(/,/,$_,-1);
	if($style eq 'g'){
		$code1=$fld[0]+100000;
		$code2=substr($code1,1);
		$code3=sprintf("%s%s",$style,$code2);
		print "&r $aml $code3\n";
	}
	if($style eq 'c'){
		$code3=sprintf("%s%s",$style,$fld[0]);
		print "&r $aml $code3\n";
	}

}
# print "&return\n";
close(IN);
